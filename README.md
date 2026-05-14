<div align="center">

```
        ____  _____    ____  __  ___
       / __ \/ ___/   / __ \/  |/  /
      / / / / __/    / /_/ / /|_/ /
     / /_/ / /___   / _, _/ /  / /
    /_____/_____/  /_/ |_/_/  /_/

   apartment hunting at the speed of cron
```

**Dearm** is a self-hosted AI agent that hunts NYC sublets while you sleep.

Every 25 minutes it scrapes [Ohana][ohana], scores every listing against
a written-down version of your taste using **Gemini 3 Flash Preview**,
and pings your **Telegram** the moment a strong match drops.

A quiet inbox most days. A clean shortlist when something good hits.

![License](https://img.shields.io/badge/license-MIT-blue.svg)
![Python](https://img.shields.io/badge/python-3.12-blue.svg)
![Postgres](https://img.shields.io/badge/postgres-16-336791.svg)
![LLM](https://img.shields.io/badge/LLM-gemini--3--flash--preview-4285f4.svg)
![Docker](https://img.shields.io/badge/docker-compose-2496ED.svg)
![Status](https://img.shields.io/badge/status-running--in--prod-success.svg)

---

[**Quickstart →**](#quickstart) &nbsp;·&nbsp;
[**How it works →**](#how-it-works) &nbsp;·&nbsp;
[**The rubric →**](docs/rubric.md) &nbsp;·&nbsp;
[**Add a scraper →**](docs/scrapers.md) &nbsp;·&nbsp;
[**The journey →**](docs/journey.md)

</div>

---

## What you actually get

A Telegram message like this, the moment a 9/10 match shows up:

```
🔥 9/10 — Spacious 2B1B in Upper West Side
$3,947/mo · 67 W 107th St, New York, NY 10025 · Upper West Side · 2BR · 1BA

This 2-bedroom full apartment in the Upper West Side is priced at $3,947/mo,
well below the ideal-band ceiling, and the lease window from June 1 to August
31 perfectly covers the summer 2026 period. The address is 4 blocks from the
1 train at 110th and within walking distance of Central Park. Description
mentions in-unit laundry and elevator.

🚩 no-dishwasher-mention

NYPD complaints within 300m YTD: 12 · listed today

Open listing →
```

That's the whole product. No daily-digest emails. No dashboard to log into.
Just a notification stream of high-scoring matches, with the listing URL,
the rationale, and the deal-flags so you can decide in three seconds whether
to open it.

---

## Why

NYC apartment hunting is a speed problem, not a search problem. The good
listings vanish in hours. Every promising apartment needs the same checklist:

> Budget. Subway distance. Photos. Amenities. Building reputation.
> Neighborhood safety. Broker outreach.

Fifteen minutes of careful work per listing, multiplied across five
neighborhoods, every day, while the best listings are aging by the hour.

Dearm is that workflow compressed into an always-on loop, with the LLM as
your filter and Telegram as the only surface. Read the long version in
[docs/journey.md](docs/journey.md).

---

## Features

- 🏗️  **Pluggable scrapers**. Built-in support for Ohana's Bubble.io Data
   API (free, structured), Parallel Extract (paid, handles JS-rendered sites
   like StreetEasy), and a direct httpx fallback. New sources slot in via a
   2-method interface.
- 🧠 **LLM-scored against your written rubric**. Score, rationale, and a
   list of `deal_flags` per listing. Hot-edit the rubric in Postgres
   without redeploying.
- 📱 **Instant Telegram notifications** the moment a match scores ≥7. No
   batching, no daily digest. Works as a Bot via long polling — no public
   URL needed.
- 🤖 **On-demand `/hunt`** — DM the bot "hunt for me" and it runs the full
   pipeline immediately, replying with `🔎 Hunting…` → match cards → `✅
   Hunt complete`.
- 🔁 **Cron-driven** every 25 min via `supercronic` inside the same
   Docker image, with a Postgres advisory lock so cron and the listener
   never double-run.
- 🌎 **Free public-data enrichment** — OSM Nominatim for geocoding, NYC
   Open Data for NYPD complaints within 300m of the address.
- 🐘 **Postgres-backed dedup, audit, and observability**. Every run lands
   in `run_log` with timing and counts. Every listing has a permanent row
   with score, rationale, and deal flags.
- 🐳 **One-command deploy** — `docker compose up --build -d` and you're
   running.
- 🪝 **Self-healing** — TCP keepalives on the lock connection, retries
   with exponential jitter on every external call, idempotent run phases.

---

## Quickstart

You'll need: Docker, a [Google AI Studio API key][gemini], a
[Telegram bot token][botfather].

```bash
git clone <this-repo> dearm && cd dearm

# 1. Configure secrets
cp .env.example .env
# edit .env — fill in GEMINI_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

# 2. Configure your taste
cp seed/seed.example.sql seed/seed.sql
# edit seed/seed.sql — pick neighborhoods, budget, and tune the rubric

# 3. Boot
docker compose up --build -d

# 4. Watch the bot come online
docker compose logs -f listener
# expect: "🤖 Bot online. Send 'hunt for me' to trigger a hunt."
```

DM your bot **hunt for me** and the first run will Telegram you any 7+
matches as it scores them.

#### Getting your Telegram chat ID

1. Create a bot via [@BotFather][botfather] → save the token to `.env`
2. DM your bot any message
3. `curl https://api.telegram.org/bot<TOKEN>/getUpdates` — copy
   `result[0].message.chat.id` into `.env`

Or just message [@userinfobot][userinfobot] to get your numeric ID directly.

---

## How it works

```mermaid
flowchart LR
    cron["🕒 supercronic<br/>every 25 min"] --> run
    listener["💬 Telegram listener<br/>'hunt for me'"] --> run

    run{{"main.run()<br/>pg_advisory_lock"}}
    run --> scrape

    subgraph pipeline ["Pipeline phases (run under one lock)"]
      direction TB
      scrape["📥 scrape<br/>Bubble API · Parallel · direct"]
      enrich["🌎 enrich<br/>geocode · NYC crime"]
      score["🧠 score<br/>Gemini 3 Flash Preview"]
      notify["📱 notify<br/>Telegram instant"]
      scrape --> enrich --> score
      score -. ">=7 inline send" .-> notify
      score --> notify
    end

    pipeline --> pg[(Postgres<br/>listings · run_log<br/>preferences · saved_searches)]

    pipeline --> tg["📲 Telegram bot"]
```

Four phases, one transaction-style run, one lock:

| Phase | Where | What |
|---|---|---|
| **scrape** | `src/scraper.py` + backends | One scraper per saved-search URL. Listings dedupe on `listing_id` (UNIQUE) so re-runs are free. |
| **enrich** | `src/enricher.py` | Nominatim geocode + NYC Open Data SODA `within_circle` for NYPD complaints. Stored as JSONB so the rubric prompt can include them. |
| **score** | `src/scorer.py` | Calls `gemini-3-flash-preview` with the rubric + listing JSON. Strict JSON `response_schema` returns `{score, rationale, deal_flags}`. |
| **notify** | `src/notifier.py` | Inline send the moment a score ≥`MIN_SCORE` lands. Backstop sweep at end of run for any inline failures. |

Deeper write-up in [docs/architecture.md](docs/architecture.md).

---

## Configuration

| Variable | Required | Description |
|---|---|---|
| `GEMINI_API_KEY` | ✅ | [aistudio.google.com][gemini] |
| `GEMINI_MODEL` | | `gemini-3-flash-preview` (default) |
| `TELEGRAM_BOT_TOKEN` | ✅ | from [@BotFather][botfather] |
| `TELEGRAM_CHAT_ID` | ✅ | your numeric chat ID |
| `PARALLEL_API_KEY` | | optional — only if you add a scraper backend that needs JS rendering ([parallel.ai](https://parallel.ai)) |
| `MIN_SCORE` | | notification threshold, default `7` |
| `POSTGRES_DB` / `POSTGRES_USER` / `POSTGRES_PASSWORD` | | container-internal Postgres credentials |
| `LOG_LEVEL` | | `INFO` (default), `DEBUG` for verbose |

Full list with defaults in [`.env.example`](.env.example).

#### Editing your rubric without rebuilding

The scoring rubric is a Postgres row. Change it on the fly:

```bash
docker compose exec db psql -U dearmnyc -d dearmnyc \
  -c "UPDATE preferences SET rubric = \$\$...new rubric...\$\$, updated_at = NOW() WHERE id = 1;"
```

Next score call uses the new rubric. No restart, no rebuild.

#### Adding or pausing saved searches

```bash
docker compose exec db psql -U dearmnyc -d dearmnyc
> INSERT INTO saved_searches (name, url) VALUES ('My new search', 'https://...');
> UPDATE saved_searches SET enabled = FALSE WHERE name = 'Some old one';
```

---

## Cost

| Component | Cost | Notes |
|---|---|---|
| **Postgres** | $0 | Container-internal, no managed service needed |
| **Ohana scraping** | $0 | Bubble.io Data API is public and rate-friendly |
| **Gemini scoring** | ~$0.05–0.50 / month | gemini-3-flash-preview at typical Flash pricing, ~300 calls/month if you have ~10 new listings/day |
| **Parallel Extract** | $0 if you skip it | Only needed for additional scrapers (StreetEasy, etc.). $80 free credit on signup. |
| **Telegram** | $0 | Bot API is free |
| **Hosting** | ~$0 to ~$5/month | Runs anywhere Docker runs — local box, $5 VPS, Fly.io, Railway |

**Realistic monthly bill for a single user: under $1.** Add a few dollars
if you run additional paid-scraper sources.

See [docs/architecture.md](docs/architecture.md) for the call-count math.

---

## Tech stack

- **Python 3.12** — [psycopg](https://www.psycopg.org/), [httpx](https://www.python-httpx.org/),
  [tenacity](https://tenacity.readthedocs.io/), [google-genai](https://pypi.org/project/google-genai/),
  [BeautifulSoup](https://www.crummy.com/software/BeautifulSoup/)
- **Postgres 16** — single container, single role, four tables
- **supercronic** — Docker-native cron with proper signal handling and stdout logging
- **tini** — PID 1 init, reaps zombies
- **Docker Compose** — four services: `db`, `init` (one-shot migrations), `agent` (cron), `listener` (Telegram long-poll)

---

## What stays human

The agent doesn't tour. It doesn't negotiate. It doesn't read the broker's
energy in the lobby. It doesn't notice the laundry room is in the basement
and the basement smells like cigarettes.

It removes the noise so you spend evenings on the *shortlist*, not the
firehose. AI as a multiplier, not a replacement. The agent gives back the
most precious resource in NYC apartment hunting: **attention.**

---

## Documentation

- [📘 docs/architecture.md](docs/architecture.md) — pipeline phases, lock design, schema rationale, failure modes
- [📕 docs/rubric.md](docs/rubric.md) — how the scoring rubric works, with a worked example
- [📗 docs/scrapers.md](docs/scrapers.md) — the scraper interface, all built-in backends, how to add a new one
- [📙 docs/deployment.md](docs/deployment.md) — production setup, monitoring, key rotation
- [📓 docs/journey.md](docs/journey.md) — the story of how this project evolved from a StreetEasy scraper through three pivots

---

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) has the full guide. The short version:

- New scrapers, new notifiers (Slack/Discord), and tests are the most-wanted contributions
- Open an issue before non-trivial PRs
- Keep diffs small and the code readable

---

## License

MIT — see [LICENSE](LICENSE).

---

<div align="center">
<sub>Built because the perfect apartment shouldn't go to whoever refreshes the fastest.</sub>
</div>

[ohana]: https://liveohana.ai
[gemini]: https://aistudio.google.com/apikey
[botfather]: https://t.me/BotFather
[userinfobot]: https://t.me/userinfobot
