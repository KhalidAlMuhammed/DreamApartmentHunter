"""Postgres data layer.

Thin functional wrappers around the four tables the pipeline cares about:
    saved_searches, listings, preferences, run_log

Connection pooling is via psycopg_pool. Every query opens a context-managed
connection from the pool and returns it on exit. Listings dedupe on
listing_id (UNIQUE), so re-running a scrape never re-scores the same row.
"""
import json
import logging
from contextlib import contextmanager
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .models import Listing, Score

log = logging.getLogger(__name__)

_pool: ConnectionPool | None = None


def init_pool(database_url: str) -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(database_url, min_size=1, max_size=4, open=True)
    return _pool


@contextmanager
def conn() -> Iterator[psycopg.Connection]:
    assert _pool is not None, "init_pool() before conn()"
    with _pool.connection() as c:
        c.row_factory = dict_row
        yield c


def get_saved_searches() -> list[dict[str, Any]]:
    with conn() as c, c.cursor() as cur:
        cur.execute("SELECT id, name, url FROM saved_searches WHERE enabled = TRUE ORDER BY id")
        return cur.fetchall()


def get_rubric() -> str:
    with conn() as c, c.cursor() as cur:
        cur.execute("SELECT rubric FROM preferences WHERE id = 1")
        row = cur.fetchone()
        if not row:
            raise RuntimeError("No rubric found in preferences. Run bootstrap.")
        return row["rubric"]


def upsert_listing(l: Listing) -> bool:
    """Returns True if this is a newly inserted listing."""
    with conn() as c, c.cursor() as cur:
        cur.execute(
            """
            INSERT INTO listings (
                listing_id, url, title, address, neighborhood,
                price_cents, bedrooms, bathrooms, sqft,
                latitude, longitude, description, raw
            ) VALUES (
                %(listing_id)s, %(url)s, %(title)s, %(address)s, %(neighborhood)s,
                %(price_cents)s, %(bedrooms)s, %(bathrooms)s, %(sqft)s,
                %(latitude)s, %(longitude)s, %(description)s, %(raw)s
            )
            ON CONFLICT (listing_id) DO NOTHING
            RETURNING id
            """,
            {
                "listing_id": l.listing_id,
                "url": l.url,
                "title": l.title,
                "address": l.address,
                "neighborhood": l.neighborhood,
                "price_cents": l.price_cents,
                "bedrooms": l.bedrooms,
                "bathrooms": l.bathrooms,
                "sqft": l.sqft,
                "latitude": l.latitude,
                "longitude": l.longitude,
                "description": l.description,
                "raw": json.dumps(l.raw),
            },
        )
        return cur.fetchone() is not None


def get_unenriched(limit: int = 25) -> list[dict[str, Any]]:
    with conn() as c, c.cursor() as cur:
        cur.execute(
            """
            SELECT id, listing_id, url, title, address, neighborhood,
                   price_cents, bedrooms, bathrooms, sqft, latitude, longitude, description
            FROM listings
            WHERE enriched_at IS NULL
            ORDER BY first_seen_at ASC
            LIMIT %s
            """,
            (limit,),
        )
        return cur.fetchall()


def save_enrichment(listing_pk: int, enrichment: dict[str, Any]) -> None:
    with conn() as c, c.cursor() as cur:
        cur.execute(
            """
            UPDATE listings
            SET enrichment = %s, enriched_at = NOW()
            WHERE id = %s
            """,
            (json.dumps(enrichment), listing_pk),
        )


def get_unscored(limit: int = 25) -> list[dict[str, Any]]:
    with conn() as c, c.cursor() as cur:
        cur.execute(
            """
            SELECT id, listing_id, url, title, address, neighborhood,
                   price_cents, bedrooms, bathrooms, sqft, latitude, longitude,
                   description, enrichment
            FROM listings
            WHERE scored_at IS NULL AND enriched_at IS NOT NULL
            ORDER BY first_seen_at ASC
            LIMIT %s
            """,
            (limit,),
        )
        return cur.fetchall()


def save_score(listing_pk: int, score: Score) -> None:
    with conn() as c, c.cursor() as cur:
        cur.execute(
            """
            UPDATE listings
            SET score = %s, rationale = %s, deal_flags = %s, scored_at = NOW()
            WHERE id = %s
            """,
            (score.value, score.rationale, json.dumps(score.deal_flags), listing_pk),
        )


def get_unnotified(min_score: int) -> list[dict[str, Any]]:
    with conn() as c, c.cursor() as cur:
        cur.execute(
            """
            SELECT id, listing_id, url, title, address, neighborhood,
                   price_cents, bedrooms, bathrooms, sqft,
                   description, enrichment, score, rationale, deal_flags
            FROM listings
            WHERE notified_at IS NULL
              AND score IS NOT NULL
              AND score >= %s
            ORDER BY score DESC, first_seen_at ASC
            """,
            (min_score,),
        )
        return cur.fetchall()


def mark_notified(listing_pks: list[int]) -> None:
    if not listing_pks:
        return
    with conn() as c, c.cursor() as cur:
        cur.execute(
            "UPDATE listings SET notified_at = NOW() WHERE id = ANY(%s)",
            (listing_pks,),
        )


def start_run() -> int:
    with conn() as c, c.cursor() as cur:
        cur.execute("INSERT INTO run_log DEFAULT VALUES RETURNING id")
        return cur.fetchone()["id"]


def finish_run(run_id: int, **counts: Any) -> None:
    cols = ", ".join(f"{k} = %({k})s" for k in counts)
    params = {**counts, "id": run_id}
    sql = f"UPDATE run_log SET finished_at = NOW(), {cols} WHERE id = %(id)s" if cols \
        else "UPDATE run_log SET finished_at = NOW() WHERE id = %(id)s"
    with conn() as c, c.cursor() as cur:
        cur.execute(sql, params)
