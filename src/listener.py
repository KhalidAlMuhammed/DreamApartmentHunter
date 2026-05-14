"""Telegram listener.

Long-polls the Bot API getUpdates endpoint and triggers an on-demand hunt
when the authorized chat sends "hunt for me" or /hunt. The cron continues to
run independently every 25 min — both share a Postgres advisory lock so they
can't double-process.

On startup the listener drains the message backlog (so old test messages
don't fire stale hunts) and registers /hunt /status /help with Telegram so
they autocomplete in the chat input.
"""
import html
import json
import logging
import threading
import time
from typing import Any

import httpx

from . import db
from .config import Config, setup_logging
from .main import run as run_pipeline
from .notifier import TelegramNotifier

log = logging.getLogger(__name__)

API_BASE = "https://api.telegram.org/bot{token}"

HELP_TEXT = (
    "👋 I'm your NYC apartment hunter.\n\n"
    "<b>Commands</b>\n"
    "• <b>hunt for me</b> — run a fresh scrape + score now\n"
    "• /hunt — same thing\n"
    "• /status — last run summary\n"
    "• /help — this message\n\n"
    "I also auto-hunt every 25 minutes on my own."
)

HUNT_TRIGGERS = {"hunt for me", "hunt", "/hunt", "/hunt@" + ""}  # extended with bot username at runtime


def main() -> None:
    cfg = Config.from_env()
    setup_logging(cfg.log_level)
    db.init_pool(cfg.database_url)

    base = API_BASE.format(token=cfg.telegram_bot_token)
    hunt_lock = threading.Lock()

    with httpx.Client(timeout=60.0) as client, \
         TelegramNotifier(cfg.telegram_bot_token, cfg.telegram_chat_id) as notifier:
        _register_commands(client, base)
        offset = _initial_offset(client, base)
        log.info("listener started, offset=%d", offset)

        notifier.send_html("🤖 Bot online. Send <b>hunt for me</b> to trigger a hunt.")

        while True:
            try:
                r = client.get(
                    f"{base}/getUpdates",
                    params={
                        "offset": offset,
                        "timeout": 30,
                        "allowed_updates": json.dumps(["message"]),
                    },
                )
                r.raise_for_status()
                updates = r.json().get("result", [])
            except httpx.HTTPError as e:
                log.warning("getUpdates failed: %s", e)
                time.sleep(5)
                continue

            for update in updates:
                offset = update["update_id"] + 1
                _handle_update(update, cfg, notifier, hunt_lock)


def _register_commands(client: httpx.Client, base: str) -> None:
    try:
        client.post(
            f"{base}/setMyCommands",
            json={
                "commands": [
                    {"command": "hunt", "description": "Run a fresh hunt now"},
                    {"command": "status", "description": "Last run summary"},
                    {"command": "help", "description": "Show help"},
                ],
            },
            timeout=10.0,
        )
    except httpx.HTTPError as e:
        log.warning("setMyCommands failed: %s", e)


def _initial_offset(client: httpx.Client, base: str) -> int:
    """Skip backlog so old test messages don't fire hunts on startup."""
    try:
        r = client.get(
            f"{base}/getUpdates",
            params={"offset": -1, "limit": 1, "timeout": 0},
            timeout=10.0,
        )
        r.raise_for_status()
        results = r.json().get("result", [])
        if results:
            return results[0]["update_id"] + 1
    except httpx.HTTPError as e:
        log.warning("initial offset probe failed: %s", e)
    return 0


def _handle_update(
    update: dict[str, Any],
    cfg: Config,
    notifier: TelegramNotifier,
    hunt_lock: threading.Lock,
) -> None:
    msg = update.get("message")
    if not msg:
        return
    chat_id = str(msg.get("chat", {}).get("id"))
    text_raw = (msg.get("text") or "").strip()
    text = text_raw.lower()
    sender = msg.get("from", {}).get("username") or msg.get("from", {}).get("id")

    if chat_id != cfg.telegram_chat_id:
        log.warning("ignoring message from unauthorized chat_id=%s sender=%s", chat_id, sender)
        return

    log.info("message from %s: %r", sender, text_raw)

    if _is_hunt_command(text):
        _start_hunt(notifier, hunt_lock)
    elif text in ("/start", "/help", "help"):
        notifier.send_html(HELP_TEXT)
    elif text in ("/status", "status"):
        notifier.send_html(_status_text())
    else:
        notifier.send_html(
            "I only respond to <b>hunt for me</b>. Try /help."
        )


def _is_hunt_command(text: str) -> bool:
    if text in {"hunt for me", "hunt", "/hunt"}:
        return True
    # /hunt@your_bot_name
    if text.startswith("/hunt@"):
        return True
    return False


def _start_hunt(notifier: TelegramNotifier, hunt_lock: threading.Lock) -> None:
    if not hunt_lock.acquire(blocking=False):
        notifier.send_html("⏳ Already hunting — sit tight.")
        return
    threading.Thread(
        target=_do_hunt, args=(notifier, hunt_lock), daemon=True
    ).start()


def _do_hunt(notifier: TelegramNotifier, hunt_lock: threading.Lock) -> None:
    try:
        notifier.send_html("🔎 Hunting…")
        rc = run_pipeline()
        if rc == 0:
            counts = _last_run_counts()
            notifier.send_html(
                "✅ Hunt complete.\n"
                f"new: <b>{counts['new_listings']}</b> · "
                f"scored: <b>{counts['scored']}</b> · "
                f"matches sent: <b>{counts['notified']}</b>"
            )
        else:
            notifier.send_html("⚠️ Hunt finished with errors. Check logs.")
    except Exception as e:
        log.exception("hunt failed")
        notifier.send_html(f"⚠️ Hunt failed: <code>{html.escape(str(e))}</code>")
    finally:
        hunt_lock.release()


def _last_run_counts() -> dict[str, int]:
    with db.conn() as c, c.cursor() as cur:
        cur.execute(
            "SELECT new_listings, enriched, scored, notified "
            "FROM run_log ORDER BY id DESC LIMIT 1"
        )
        row = cur.fetchone()
    return row or {"new_listings": 0, "enriched": 0, "scored": 0, "notified": 0}


def _status_text() -> str:
    with db.conn() as c, c.cursor() as cur:
        cur.execute(
            "SELECT started_at, finished_at, new_listings, enriched, scored, notified, error "
            "FROM run_log ORDER BY id DESC LIMIT 1"
        )
        row = cur.fetchone()
    if not row:
        return "No runs yet."
    err = f"\nerror: <code>{html.escape(row['error'])}</code>" if row.get("error") else ""
    return (
        "<b>Last run</b>\n"
        f"started: {row['started_at']}\n"
        f"finished: {row['finished_at']}\n"
        f"new: {row['new_listings']} · enriched: {row['enriched']} · "
        f"scored: {row['scored']} · notified: {row['notified']}"
        f"{err}"
    )


if __name__ == "__main__":
    main()
