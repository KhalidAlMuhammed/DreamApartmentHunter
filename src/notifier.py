"""Telegram notifier.

Sends one HTML-formatted message per match via the Bot API sendMessage
endpoint. Messages over Telegram's 4096-char cap are split on newline
boundaries so HTML tags never get truncated mid-element.
"""
import html
import logging
import time
from typing import Any

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential_jitter

log = logging.getLogger(__name__)

TELEGRAM_MAX_LEN = 4096


class TelegramNotifier:
    def __init__(self, bot_token: str, chat_id: str, timeout: float = 15.0):
        self._url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        self._chat_id = chat_id
        self._client = httpx.Client(timeout=timeout)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "TelegramNotifier":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def send_html(self, text: str) -> None:
        """Telegram caps each message at 4096 chars in HTML mode.
        We split into multiple messages instead of truncating, so no content is lost."""
        for chunk in _split_for_telegram(text, TELEGRAM_MAX_LEN):
            self._send_one(chunk)
            time.sleep(0.05)

    @retry(stop=stop_after_attempt(4), wait=wait_exponential_jitter(initial=1, max=20))
    def _send_one(self, text: str) -> None:
        r = self._client.post(
            self._url,
            json={
                "chat_id": self._chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": False,
            },
        )
        if r.status_code == 429:
            retry_after = int(r.json().get("parameters", {}).get("retry_after", 5))
            log.warning("telegram 429, sleeping %ds", retry_after)
            time.sleep(retry_after)
            r = self._client.post(self._url, json={
                "chat_id": self._chat_id, "text": text, "parse_mode": "HTML",
            })
        r.raise_for_status()


def _split_for_telegram(text: str, max_len: int) -> list[str]:
    """Split on newline boundaries when possible, hard-split otherwise.
    Our HTML tags never span newlines (see _render_match), so newline splits
    are safe and don't break <b>/<a>/<i> entities."""
    if len(text) <= max_len:
        return [text]
    chunks: list[str] = []
    cur = ""
    for line in text.split("\n"):
        if len(line) > max_len:
            if cur:
                chunks.append(cur)
                cur = ""
            for i in range(0, len(line), max_len):
                chunks.append(line[i : i + max_len])
            continue
        candidate = f"{cur}\n{line}" if cur else line
        if len(candidate) > max_len:
            chunks.append(cur)
            cur = line
        else:
            cur = candidate
    if cur:
        chunks.append(cur)
    return chunks


def send_matches(notifier: TelegramNotifier, matches: list[dict[str, Any]]) -> None:
    if len(matches) > 1:
        notifier.send_html(_summary_header(matches))
        time.sleep(0.4)
    for m in matches:
        notifier.send_html(_render_match(m))
        time.sleep(0.4)


def _summary_header(matches: list[dict[str, Any]]) -> str:
    top = matches[0]["score"]
    return (
        f"🏙️ <b>{len(matches)} new NYC match{'es' if len(matches) != 1 else ''}</b>"
        f" · top score <b>{top}/10</b>"
    )


def _render_match(m: dict[str, Any]) -> str:
    title = html.escape(m.get("title") or m.get("address") or "Listing")
    score = m["score"]
    emoji = "🔥" if score >= 9 else "🏠"
    lines: list[str] = [f"{emoji} <b>{score}/10</b> — {title}"]

    facts: list[str] = []
    if price := m.get("price_cents"):
        facts.append(f"<b>${price // 100:,}/mo</b>")
    if addr := m.get("address"):
        facts.append(html.escape(addr))
    if nbhd := m.get("neighborhood"):
        facts.append(html.escape(nbhd))
    bb = []
    if (b := m.get("bedrooms")) is not None:
        bb.append(f"{_n(b)}BR")
    if (b := m.get("bathrooms")) is not None:
        bb.append(f"{_n(b)}BA")
    if (s := m.get("sqft")):
        bb.append(f"{s} sqft")
    if bb:
        facts.append(" · ".join(bb))
    if facts:
        lines.append(" · ".join(facts))

    if rationale := m.get("rationale"):
        lines.append("")
        lines.append(html.escape(rationale))

    if flags := m.get("deal_flags"):
        lines.append("")
        lines.append("🚩 " + html.escape(", ".join(flags)))

    if enr := m.get("enrichment"):
        sig = _enrichment_signal(enr)
        if sig:
            lines.append("")
            lines.append(f"<i>{sig}</i>")

    lines.append("")
    lines.append(f'<a href="{html.escape(m["url"])}">Open listing →</a>')
    return "\n".join(lines)


def _enrichment_signal(enr: dict[str, Any]) -> str:
    bits: list[str] = []
    if crime := enr.get("crime"):
        if (total := crime.get("total")) is not None:
            bits.append(f"NYPD complaints within 300m YTD: {total}")
    if (reddit := enr.get("reddit")) is not None:
        bits.append(f"{len(reddit)} Reddit mention{'s' if len(reddit) != 1 else ''}")
    return " · ".join(html.escape(b) for b in bits)


def _n(v: Any) -> str:
    f = float(v)
    return str(int(f)) if f.is_integer() else str(f)
