# The journey

How this project actually got built. Not the architecture — the
*archaeology*. Every dead end, pivot, and "wait, that's the thing"
moment, in order. If you're learning to scrape stubborn sites or build
LLM agents, the dead ends are more useful than the final design.

---

## Why a bot at all

I'd just moved to NYC. I'd lost my dream apartment — a 2-bed in
Brooklyn, in-unit laundry, no broker fee — to someone faster. By the
time I got to the listing it was two days old. Someone else rented it.

The annoying part is I knew exactly what to do. I just had to do it
fast and consistently:

1. Open the listing. Check price.
2. Paste the address into Maps. Subway distance?
3. Skim the photos. Real or staged?
4. Check Reddit for the building/management.
5. Cross-check the NYC crime map.
6. If still good, message the broker.

Fifteen minutes of careful work per listing. Multiplied across five
neighborhoods. Every day. While the best listings aged by the hour.

That's a job for an agent.

---

## v0: scrape StreetEasy directly with httpx

I started where the
[reference article](https://every.to/p/i-built-an-ai-agent-that-found-my-dream-nyc-apartment)
started. Hit the StreetEasy search URL with realistic User-Agent
headers, parse the embedded `__NEXT_DATA__` JSON, drop the listings
into Postgres.

```python
r = httpx.get(search_url, headers={"User-Agent": "Mozilla/5.0..."})
soup = BeautifulSoup(r.text, "lxml")
data = json.loads(_NEXT_DATA_RE.search(r.text).group(1))
```

Worked locally from a residential IP. Pushed to a server. **Captcha
within minutes.** StreetEasy sits behind PerimeterX (HUMAN), and they
fingerprint datacenter IPs in seconds.

**Lesson:** anti-bot is the rule for any site with brokers as customers,
not the exception.

---

## v1: Parallel Extract for the StreetEasy bypass

Brought in [Parallel Extract](https://parallel.ai). Pay-per-call API
that runs a real browser, handles fingerprinting, returns
LLM-friendly markdown.

```python
r = httpx.post(
    "https://api.parallel.ai/v1/extract",
    headers={"x-api-key": ...},
    json={"urls": [search_url], "advanced_settings": {"full_content": True}},
)
markdown = r.json()["results"][0]["full_content"]
```

This worked. Parallel returned 7,200 chars of clean markdown with all
listings on the page. But I had to *parse* the markdown — Parallel
doesn't return structured listings.

**First parser bug:** my regex assumed StreetEasy's URLs looked like
`/rental/<numeric-id>` (the old format). They actually look like
`/building/<slug>/<unit>` now. Got 0 listings on the first run despite
24 link matches in the markdown.

**Second parser bug:** my context window for prices scooped 250 chars
*before* each listing link. The "Max $4,500" header at the top of the
page was getting matched as the first listing's price. Switched to
forward-only context and the prices snapped into place.

**Lesson:** the first version of every parser is wrong. Build it with
the actual response in front of you, not from intuition.

---

## v2: pivoted from /for-rent to /sublets — wrong haystack realized

I was using the right tool but the wrong source. StreetEasy
`/for-rent/` is overwhelmingly **12-month leases**. I needed a
**summer 3-month sublet**.

Shipped a strict rubric: HARD GATE if the listing description didn't
explicitly mention "short-term" / "3-month" / "summer" / "sublet" etc.

The rubric worked perfectly. **Every single listing got capped at 3.**

Zero notifications.

**Lesson:** if your rubric is filtering 100% of inventory, the rubric
isn't the problem. The data source is.

---

## v3: Ohana — the right haystack

The reference article didn't mention Ohana, but the user knew about it
— [liveohana.ai](https://liveohana.ai), specifically built for NYC
short-term sublets. 13,000+ furnished listings, 30-day-to-12-month
stays, hosts include college students subletting their apartments for
the summer.

Pivoted the scraper to Ohana's `/sublet/new-york-city` page via
Parallel Extract. Got 15 listings on page 1.

**Problem:** none of them were 2BR full apartments. Page 1 was studios,
1BRs, and private rooms. The 2BRs were on later pages.

**Tried `?page=2`.** Parallel returned the same 15 listings. The
pagination param was being ignored.

**Tried `/sublet/new-york-city/page/2`.** Same 15.

Realized: Ohana is a React SPA. Pagination is JS-driven, not
URL-driven. Static fetch (even via Parallel's rendering) sees only the
initial server response, which is always page 1.

---

## v4: switched to /search/<city> — different problem

Ohana's `/search/<city>` endpoint shows different listings than
`/sublet/<city>`, including more variety (2BRs do appear here). It
also includes:

- Explicit lease date ranges (e.g. "May 14 - Aug 20")
- "Posted today" / "Posted yesterday" markers

But — **no listing URLs in the markdown.** The cards on `/search` are
JS button components, not `<a>` tags. Click handlers don't survive
markdown extraction.

Worked around it by synthesizing a `listing_id` from
`{host}-{city}-{dates}-{price}-{beds}` and pointing the Telegram URL
at `https://liveohana.ai/search/<host>` (a search filtered to the
host's listings).

Found Yiran's apartment! Scored it … **3**. Because:

- Rubric required LIC explicitly named — but Ohana's `/search` only
  said "Queens"
- Rubric required dates with explicit year — but Ohana's `/search`
  said "May 14 - Aug 20", no year

Patched the rubric: "Treat 'Queens' on Ohana as LIC-by-default", "treat
year-less dates as the next future occurrence." Re-scored Yiran. **9.**

Telegram fired. ✅

But still no real URL. The URL was a generic search page, not
`/listing/<slug>`.

**Lesson:** rubric and data source have to be co-designed. You can't
write a strict rubric against fuzzy data.

---

## v5: the Bubble.io discovery

The user pasted me Yiran's actual URL:

```
https://liveohana.ai/listing/modern-apartment-in-lic?location=...
```

So the slug exists somewhere. Just not in the rendered markdown.

Tried Parallel with explicit "find embedded `__NEXT_DATA__` JSON"
objective. Nothing. Tried fetching the raw HTML directly. **44KB of
HTML, zero `/listing/` references** — pure JS render, no SSR.

Then tried `curl https://liveohana.ai/api/listings`. 404. But the 404
page contained:

```html
<script>window.bubble_session_uid = '...'</script>
```

**Ohana is a Bubble.io app.** Bubble apps expose a public Data API at
`/api/1.1/obj/<type>` by default unless the developer turns it off.

```bash
curl https://liveohana.ai/api/1.1/obj/listing
# HTTP 200, 933KB of JSON, 139 fields per listing
```

**Slug. Address. Lat/lng. ISO dates. Price as a number. Live status.
Everything.**

Replaced the Parallel-on-/search scraper with a 200-line direct API
client. Cost dropped from $0.005/scrape to free. Quality went up
across the board.

**Lesson:** before writing a markdown scraper, check the network tab.
Most modern sites expose a JSON API somewhere, even if it's not
documented. No-code platforms (Bubble, Webflow, Framer) almost always do.

---

## v6: the bug that wasn't

After switching to the Bubble API, I edited the rubric and re-ran
init. Yiran's listing scored 3 again.

Spent 10 minutes debugging the rubric language. Finally checked what
was actually in the database:

```sql
SELECT rubric FROM preferences WHERE id = 1;
```

The DB had the **old** rubric. My edits weren't persisting.

Reason: `seed/seed.sql` is COPYed into the Docker image at build time.
`docker compose run --rm init` was using the *cached* image with the
old seed. Needed `--build` to rebuild the init image:

```bash
docker compose run --rm --build init
```

Re-ran. Yiran scored 8. Telegram fired with the actual `/listing/<slug>`
URL.

**Lesson:** in containerized systems, "I edited the file" and "the
running process sees the file" are not the same statement. Always
ask: which image, which volume, which build cache.

---

## v7: the lock leak

During development I rebuilt the listener container ~30 times. One of
those rebuilds killed a thread that was mid-hunt, which left the
Postgres advisory lock connection orphaned.

Symptom: subsequent hunts logged "another run is in progress; skipping"
forever. Lock holder pid was idle for 10+ minutes.

Root cause: `pg_advisory_lock` is per-connection. When the listener
container died mid-hunt, the connection sat idle from the OS's
perspective — TCP keepalive defaults to ~2 hours. Postgres held the
lock the whole time.

Fix:

```python
lock_conn = psycopg.connect(
    cfg.database_url,
    autocommit=True,
    keepalives=1,
    keepalives_idle=30,
    keepalives_interval=10,
    keepalives_count=3,
)
```

Now Postgres detects dead connections in ~60 seconds and releases
their locks.

**Lesson:** any long-held resource needs a heartbeat. TCP without
keepalives behaves badly when one side dies ungracefully.

---

## What I'd do differently

If I were starting from scratch tomorrow:

1. **Probe the data source's API surface FIRST.** Before writing any
   parser, check `/api/`, `/sitemap.xml`, network tab, Bubble's
   Data API path. The right scraper for Ohana was always going to be
   the Bubble API — I just didn't know to look for it.

2. **Write the rubric to the actual data, not the ideal data.** I
   wrote rubrics that required information the source didn't expose
   ("must explicitly say LIC", "must include lease year"). Resulted
   in 100% rejection rates. Better to start lenient and tighten as
   you see what the data actually looks like.

3. **Test with `git status` clean.** Stale state was the cause of half
   the bugs — old listings under stale rubrics, cached Docker images,
   leaked locks. A fresh DB + fresh build at each major checkpoint
   would have saved hours.

4. **Add real cost telemetry from day one.** Token counts per Gemini
   call, dollars-spent dashboards. I estimated retroactively. With
   numbers in front of me earlier I'd have caught the duplicate
   scoring across `ohana-search` / `ohana-api` namespaces sooner.

---

## What worked

- **Postgres as queue.** Each phase reads `WHERE x IS NULL`, writes
  the timestamp, moves on. No Redis, no Celery, no DAG runner. The
  database is the work-tracking system.
- **Pluggable scraper interface.** Swapping Ohana from
  `/sublet` markdown → `/search` markdown → Bubble API was a 200-line
  diff each time. The rest of the pipeline didn't care.
- **Rubric in DB, not code.** Editing the rubric without redeploying
  meant I could iterate on scoring while a hunt was in flight. Saved
  dozens of build cycles.
- **Inline notify.** Sending the Telegram card the moment a listing
  scores ≥7 (instead of at end-of-run) made the experience feel
  *fast*. Matches arrive in 5–10 seconds, not 2 minutes.
- **Advisory lock.** One process at a time, no double-billing of
  Gemini, no race conditions. ~10 lines of code, paid back many times
  over.

---

## Final shape

```
4 containers      (db, init, agent, listener)
~1,500 LOC        (Python 3.12)
4 docs            (architecture, rubric, scrapers, deployment)
1 advisory lock
1 Postgres        (5 tables)
N scrapers        (3 built-in, easy to add)
Free to run       (modulo a $5 VPS if you don't self-host)
```

And the apartment? Watching the inbox. The system pings me when
something good drops. That was always the goal.
