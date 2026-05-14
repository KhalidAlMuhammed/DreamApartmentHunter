# Architecture

A long-form walkthrough of every design decision in Dearm. If you only want
the picture, see the diagram in the [README](../README.md#how-it-works).

---

## The shape of a hunt

A "hunt" is one full pass through the four-phase pipeline:

```
   scrape  ─►  enrich  ─►  score  ─►  notify
     │           │           │            │
     ▼           ▼           ▼            ▼
   listings   enrichment   score        notified_at
   (insert)   (update)     (update)     (update)
```

All four phases run inside a single `main.run()` invocation, which is
itself wrapped in a Postgres advisory lock so two processes can't run
hunts concurrently.

There are exactly two callers of `run()`:

1. **supercronic** inside the `agent` container, firing every 25 min via
   `crontab`.
2. **The Telegram listener** in the `listener` container, when the
   authorized chat sends "hunt for me" or `/hunt`.

The lock is a `pg_try_advisory_lock(727271)` on a dedicated Postgres
connection held for the entire run. If the second caller fires while the
first is still running, it logs `another run is in progress; skipping`
and exits cleanly with code 0. No retry storms, no double-billing of
Gemini calls.

---

## Why four phases (and why this order)

Each phase is **idempotent** and **resumable**:

- **scrape** — `INSERT … ON CONFLICT (listing_id) DO NOTHING`.
  Scraping the same URL twice never produces duplicate rows. New
  listings get a row with `enriched_at = NULL`, `scored_at = NULL`,
  `notified_at = NULL`.
- **enrich** — `WHERE enriched_at IS NULL`. If a previous run died
  mid-enrich, the next run picks up exactly the rows that need it.
- **score** — `WHERE scored_at IS NULL AND enriched_at IS NOT NULL`.
  Same pattern.
- **notify** — `WHERE notified_at IS NULL AND score >= MIN_SCORE`.
  A listing already in your Telegram never reappears.

This is the "queue-table" pattern. No background job server, no Redis,
no Celery. Postgres is the queue, and `WHERE x IS NULL` is the dequeue.

The phase boundaries also let us **commit progress incrementally**.
If Gemini rate-limits us mid-score-phase, the listings we already scored
stay scored; the remaining ones get picked up next run.

---

## The advisory lock

```python
RUN_LOCK_KEY = 727271

lock_conn = psycopg.connect(
    cfg.database_url,
    autocommit=True,
    keepalives=1,
    keepalives_idle=30,
    keepalives_interval=10,
    keepalives_count=3,
)
try:
    got = lock_conn.execute("SELECT pg_try_advisory_lock(%s)",
                            (RUN_LOCK_KEY,)).fetchone()[0]
    if not got:
        log.info("another run is in progress; skipping")
        return 0
    return _run_phases(cfg)
finally:
    lock_conn.execute("SELECT pg_advisory_unlock(%s)", (RUN_LOCK_KEY,))
    lock_conn.close()
```

Two non-obvious choices here:

**TCP keepalives.** A killed listener container leaves an idle Postgres
connection. Without keepalives, the OS would hold that TCP socket open
for ~2 hours before noticing it's dead, during which time the advisory
lock is "held" and no hunts run. Keepalives at 30s/10s/3 cause Postgres
to reap the dead connection in ~60s, and the lock is released along with it.

**Dedicated lock connection (not the pool).** Advisory locks are
per-connection. If we used a connection from the pool that gets returned
mid-run, the lock would be released early. A dedicated `psycopg.connect()`
held in `lock_conn` for the entire run guarantees the lock survives until
we explicitly release it.

---

## Inline notify vs. backstop notify

Originally the pipeline waited until the end of `run()` to send all
matches in one batch. After a few iterations we changed to **inline
notify** — the moment a listing scores ≥7, send the Telegram card
*before* moving on to the next listing.

```python
# In score phase, per listing:
score = scorer.score(rubric, row)
db.save_score(row["id"], score)
if score.value >= cfg.min_score:
    send_matches(notifier, [match])
    db.mark_notified([row["id"]])
```

User experience win: a 9/10 match arrives in your phone within 5–10
seconds of being scraped, instead of waiting up to 2 minutes for the
full pipeline to complete.

The notify phase still exists as a **backstop sweeper** for any inline
send that failed transiently (Telegram outage, network blip). It picks
up `notified_at IS NULL AND score >= MIN_SCORE` rows the next run
encounters them.

---

## Pluggable scrapers

Every scraper backend implements two methods:

```python
class Scraper:
    polite_delay_s = 1.0

    def fetch_search(self, url: str) -> list[Listing]: ...
    def fetch_detail(self, url: str) -> dict: ...

    def __enter__(self): return self
    def __exit__(self, *_): self.close()
```

`get_scraper(cfg, search_url)` picks the backend per-saved-search by
URL host:

```python
if "liveohana.ai/api/" in search_url:   return OhanaBubbleScraper()
if cfg.parallel_api_key:                return ParallelExtractScraper(...)
return StreetEasyScraper(...)
```

This is a deliberate choice. The same agent can scrape multiple sources
in one run, each via the optimal backend for its API surface.

Three backends ship out of the box:

1. **`OhanaBubbleScraper`** — calls Ohana's public Bubble.io Data API
   directly. Returns rich JSON with slugs, addresses, dates, prices.
   Free. Rate-limit-friendly. Recommended for any new Bubble.io site.
2. **`ParallelExtractScraper`** — POSTs to
   `https://api.parallel.ai/v1/extract`, gets back rendered markdown,
   regex-parses listing links. Used for sites that aggressively block
   datacenter scrapers (StreetEasy, etc.). Pay-per-call.
3. **`StreetEasyScraper`** — direct httpx with realistic headers,
   parses StreetEasy's `__NEXT_DATA__` JSON or HTML cards. Works from a
   residential IP for low volume; gets challenged from server IPs.
   Useful for local development.

Long write-up in [docs/scrapers.md](scrapers.md).

---

## Schema

Five tables:

```sql
saved_searches  (id, name, url, enabled, created_at)
listings        (id, listing_id UNIQUE, source, url, title, address,
                 neighborhood, price_cents, bedrooms, bathrooms, sqft,
                 latitude, longitude, description, raw JSONB,
                 first_seen_at, enriched_at, enrichment JSONB,
                 scored_at, score, rationale, deal_flags JSONB,
                 notified_at)
preferences     (id PRIMARY KEY DEFAULT 1, rubric, updated_at)
run_log         (id, started_at, finished_at, new_listings, enriched,
                 scored, notified, error)
```

Schema choices worth calling out:

- **`listing_id` is `TEXT UNIQUE`, not the primary key.** It's the
  natural ID from the source (e.g. `ohana/spacious-2b1b-in-upper-west-side`).
  Different scrapers can produce different formats; the `UNIQUE` constraint
  enforces dedup, and the `id SERIAL` PK keeps internal joins cheap.
- **JSONB for `raw`, `enrichment`, `deal_flags`.** Schema-flexible
  storage for fields that vary by source. The `raw->>'source'` field
  doubles as a backend tag for analytics.
- **Partial indexes for queue lookups.**

  ```sql
  CREATE INDEX idx_listings_unscored
    ON listings (id) WHERE scored_at IS NULL;
  CREATE INDEX idx_listings_unnotified
    ON listings (id) WHERE notified_at IS NULL AND score IS NOT NULL;
  ```

  These let the score and notify phases find their work in O(log N)
  no matter how many old rows are in the table.
- **`run_log` for observability.** Every run inserts a row at start,
  updates it at finish with counts and any error. Lets you monitor:
  `SELECT * FROM run_log ORDER BY id DESC LIMIT 20;`

Migrations live in `migrations/` and are applied by the one-shot
`init` container at compose-up.

---

## Failure modes (and what we do about them)

| Failure | Behavior | Recovery |
|---|---|---|
| Scrape API down | Phase logs warning, scrape returns 0 new | Next cron tick retries. No DB writes mean no corruption. |
| Enrich (Nominatim, NYC Open Data) timeout | Per-listing `try/except`; saves `{"error": "..."}` to `enrichment` JSONB | Listing scored anyway with empty enrichment. Lower fidelity, not a blocker. |
| Gemini rate-limit / quota | Per-listing `try/except` in score phase; tenacity retries with exponential jitter (3 attempts) | Listings that fail all retries stay unscored, picked up next run. |
| Telegram 429 | Notifier reads `retry_after` from response, sleeps, retries once | Inline send may fail; backstop notify phase catches it next run. |
| Listener killed mid-hunt | Lock connection closes via TCP keepalive ~60s later | Next cron tick or manual hunt acquires lock cleanly. |
| Listener container crashes | Docker restart policy `unless-stopped` brings it back | Backlog drained on startup so old test messages don't fire. |
| Two hunts try to run at once | `pg_try_advisory_lock` returns `false` for the second one | Second hunt logs and exits cleanly. |
| New scraper backend has a bug | Per-search `try/except` in `scrape_all` | Other saved searches still run. |

---

## Compose layout

```
                ┌─────────────────────────────────────────┐
                │            docker-compose               │
                ├─────────────────────────────────────────┤
                │                                         │
                │   db (postgres:16-alpine)               │
                │     ▲                                   │
                │     │ healthcheck                       │
                │     │                                   │
                │   init   one-shot, applies migrations + │
                │          seed.sql, then exits 0         │
                │     ▲                                   │
                │     │ depends_on: completed_successfully│
                │     │                                   │
                │   agent     supercronic + crontab       │
                │   listener  long-poll Telegram          │
                │                                         │
                └─────────────────────────────────────────┘
```

`init` is the boundary between "schema is ready" and "the rest of the
system runs". Both `agent` and `listener` `depends_on:` it with
`condition: service_completed_successfully`, which means they don't
even start until the migrations + seed are applied.

This keeps three concerns clean:

1. The agent's image doesn't have to know about migrations.
2. Schema changes don't require restarting the running services.
3. The seed file is the source of truth for searches and rubric —
   re-run init to redeploy them.

---

## What's NOT here (and why)

- **No Redis / Celery / RQ.** Postgres is the queue. The
  `WHERE x IS NULL` pattern is good enough for this scale and removes a
  whole moving part.
- **No background job framework.** The pipeline is a 100-line `run()`
  function. No DAG, no decorators. If it grows past 200 lines we'll
  reconsider.
- **No web UI.** Telegram is the surface. Adding a Next.js dashboard
  would 5× the codebase for a feature most users won't use.
- **No multi-tenant rubrics.** One bot, one user, one rubric. Splitting
  by chat ID is straightforward but not done — see CONTRIBUTING.md.
- **No tests yet.** Honest. Contributions welcome.
- **No type-checked CI.** The code uses type hints; adding `mypy --strict`
  in CI is on the list.

---

## Cost analysis (fully detailed)

For a single user with the default 5-saved-search NYC config:

```
Cron: 25-min cadence × 24 hr × 30 days  = ~1,728 runs / month

Per run (typical day with 10-20 new listings):
  - 3 Bubble API calls (NYC/Queens/Brooklyn)         = $0
  - 0 detail fetches (Bubble API includes everything) = $0
  - 10-20 Nominatim geocodes                          = $0 (free, polite)
  - 10-20 NYC Open Data SODA queries                  = $0 (free)
  - 10-20 Gemini scoring calls                        ≈ $0.001-0.005
  - 0-2 Telegram sendMessage calls                    = $0

Monthly Gemini cost: ~300-600 calls × ~5,000 input + 300 output tokens
                   ≈ 1.5-3M input tokens + 90-180K output tokens
                   ≈ $0.15 - $1.20 / month at typical Flash pricing
```

Add a $5/month VPS if not self-hosting and you're under $7/month total.
The free tiers easily cover light personal use.
