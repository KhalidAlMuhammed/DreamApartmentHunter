"""Pipeline orchestrator.

A single run executes four phases in order, all under a Postgres advisory
lock so cron and the listener can't step on each other:

    scrape  -> upsert new listings
    enrich  -> geocode + NYC Open Data crime within 300m
    score   -> Gemini against the rubric, instant Telegram if >= MIN_SCORE
    notify  -> backstop sweep for any unnotified >= MIN_SCORE rows

Invoked by supercronic every 25 minutes (see /app/crontab) and on demand by
the Telegram listener when the user sends "hunt for me".
"""
import logging
import sys
import traceback

import psycopg

from . import db
from .config import Config, setup_logging
from .enricher import Enricher
from .notifier import TelegramNotifier, send_matches
from .scorer import Scorer
from .scraper import get_scraper, scrape_all

log = logging.getLogger(__name__)

# Stable advisory-lock key so cron + listener can't double-run the pipeline.
RUN_LOCK_KEY = 727271


def run() -> int:
    cfg = Config.from_env()
    setup_logging(cfg.log_level)
    db.init_pool(cfg.database_url)

    # TCP keepalives so a killed listener/agent doesn't leave the lock held for
    # the OS-default ~2 hours — Postgres reaps the dead connection in ~60s.
    lock_conn = psycopg.connect(
        cfg.database_url,
        autocommit=True,
        keepalives=1,
        keepalives_idle=30,
        keepalives_interval=10,
        keepalives_count=3,
    )
    try:
        with lock_conn.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(%s)", (RUN_LOCK_KEY,))
            got = cur.fetchone()[0]
        if not got:
            log.info("another run is in progress; skipping")
            return 0
        return _run_phases(cfg)
    finally:
        with lock_conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock(%s)", (RUN_LOCK_KEY,))
        lock_conn.close()


def _run_phases(cfg: Config) -> int:
    run_id = db.start_run()
    counts = {"new_listings": 0, "enriched": 0, "scored": 0, "notified": 0}
    try:
        counts["new_listings"] = _scrape_phase(cfg)
        counts["enriched"] = _enrich_phase(cfg)
        scored, inline_notified = _score_phase(cfg)
        counts["scored"] = scored
        counts["notified"] = inline_notified + _notify_phase(cfg)
        db.finish_run(run_id, **counts)
        log.info("run done: %s", counts)
        return 0
    except Exception as e:
        log.error("run failed: %s\n%s", e, traceback.format_exc())
        db.finish_run(run_id, error=str(e), **counts)
        return 1


def _scrape_phase(cfg: Config) -> int:
    searches = db.get_saved_searches()
    if not searches:
        log.warning("no enabled saved searches; skipping scrape")
        return 0
    listings = scrape_all(searches, cfg)
    new = 0
    # Sources that already include a full description from the search response
    # — no per-listing detail fetch required.
    no_detail_sources = {"ohana-search", "ohana-api"}
    for l in listings:
        inserted = db.upsert_listing(l)
        if not inserted:
            continue
        new += 1
        if l.description:
            continue
        if l.raw.get("source") in no_detail_sources:
            continue
        # Per-listing detail fetch using the same backend that scraped the search
        scraper = get_scraper(cfg, search_url=l.url)
        try:
            with scraper:
                detail = scraper.fetch_detail(l.url)
        except Exception as e:
            log.warning("detail fetch failed for %s: %s", l.listing_id, e)
            continue
        if desc := (detail or {}).get("description"):
            with db.conn() as c, c.cursor() as cur:
                cur.execute(
                    "UPDATE listings SET description = %s, raw = raw || %s::jsonb "
                    "WHERE listing_id = %s",
                    (desc, '{"detail_fetched": true}', l.listing_id),
                )
    log.info("scrape phase: %d new listings", new)
    return new


def _enrich_phase(cfg: Config) -> int:
    pending = db.get_unenriched(limit=50)
    if not pending:
        return 0
    n = 0
    with Enricher(user_agent=cfg.user_agent, reddit_user_agent=cfg.reddit_user_agent) as e:
        for row in pending:
            try:
                enrichment = e.enrich(row)
                db.save_enrichment(row["id"], enrichment)
                n += 1
            except Exception as exc:
                log.warning("enrich failed for %s: %s", row["listing_id"], exc)
                db.save_enrichment(row["id"], {"error": str(exc)})
    log.info("enrich phase: %d listings", n)
    return n


def _score_phase(cfg: Config) -> tuple[int, int]:
    """Score and notify-the-moment-we-find-a-match.

    Returns (scored_count, inline_notified_count). Any listing that scores
    >= MIN_SCORE is sent to Telegram immediately, then marked notified, so the
    user gets a ping the moment a match is found instead of waiting for the
    full pipeline to finish.
    """
    pending = db.get_unscored(limit=50)
    if not pending:
        return 0, 0
    rubric = db.get_rubric()
    scorer = Scorer(api_key=cfg.gemini_api_key, model=cfg.gemini_model)
    n_scored = 0
    n_notified = 0
    notifier = TelegramNotifier(cfg.telegram_bot_token, cfg.telegram_chat_id)
    try:
        for row in pending:
            try:
                score = scorer.score(rubric, row)
                db.save_score(row["id"], score)
                n_scored += 1
                log.info("scored %s -> %d", row["listing_id"], score.value)

                if score.value >= cfg.min_score:
                    match = {
                        **row,
                        "score": score.value,
                        "rationale": score.rationale,
                        "deal_flags": score.deal_flags,
                    }
                    try:
                        send_matches(notifier, [match])
                        db.mark_notified([row["id"]])
                        n_notified += 1
                    except Exception as send_err:
                        log.warning(
                            "inline notify failed for %s (will retry in notify phase): %s",
                            row["listing_id"], send_err,
                        )
            except Exception as exc:
                log.warning("score failed for %s: %s", row["listing_id"], exc)
    finally:
        notifier.close()
    log.info("score phase: %d scored, %d notified inline", n_scored, n_notified)
    return n_scored, n_notified


def _notify_phase(cfg: Config) -> int:
    matches = db.get_unnotified(min_score=cfg.min_score)
    if not matches:
        return 0
    with TelegramNotifier(cfg.telegram_bot_token, cfg.telegram_chat_id) as t:
        send_matches(t, matches)
    db.mark_notified([m["id"] for m in matches])
    log.info("notify phase: telegrammed %d matches", len(matches))
    return len(matches)


if __name__ == "__main__":
    sys.exit(run())
