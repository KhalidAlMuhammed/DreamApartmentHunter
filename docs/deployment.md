# Deployment

The whole stack is four containers and a Postgres volume. It runs the
same way on a laptop, a $5 VPS, Fly.io, Railway, or your home server.

This page covers production-grade deployment: what to think about
beyond `docker compose up`.

---

## Where to host

| Host | Best for | Notes |
|---|---|---|
| **Local machine / NAS** | Personal use, $0 | Stays running as long as the box does. Restart docker on boot. |
| **$5/month VPS** (DigitalOcean, Linode, Hetzner) | "Set it and forget it" | Plenty of headroom for one user. Easiest production posture. |
| **Fly.io** | Hands-off, region of your choice | One Machine for `agent`+`listener`, one for `db`. Free tier covers single-user. |
| **Railway / Render** | One-click deploys | Higher monthly cost (~$10) but zero ops. |
| **Home server / Pi** | Privacy maximalists | Works fine. Just make sure the disk doesn't fill up — Postgres data + logs grow. |

Avoid free-tier platforms that aggressively sleep idle services
(Heroku-style). The cron has to fire every 25 min uninterrupted.

---

## First-time production setup

```bash
# 0. Clone on the production host
git clone <your-fork> dearm && cd dearm

# 1. Secrets
cp .env.example .env
# IMPORTANT: change POSTGRES_PASSWORD to something strong.
# Fill in GEMINI_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID.

# 2. Personalize
cp seed/seed.example.sql seed/seed.sql
# Edit seed/seed.sql — your saved searches and rubric.

# 3. Boot
docker compose up --build -d

# 4. Verify
docker compose ps
# all four services should be Up; init should show "Exited (0)"
docker compose logs -f listener
# expect "🤖 Bot online" message in your Telegram within ~10s

# 5. First hunt
# DM your bot "hunt for me" — first run will scrape, score, and notify
```

---

## Telegram bot setup, in detail

1. Open [@BotFather](https://t.me/BotFather) in Telegram.
2. Send `/newbot`, follow the prompts. **Save the token** — paste into
   `.env` as `TELEGRAM_BOT_TOKEN`. Don't commit it.
3. (Optional but nice) `/setdescription`, `/setabouttext`,
   `/setuserpic` to give your bot a profile.
4. DM your bot from your account. Any message is fine — `/start` is
   conventional.
5. Get your numeric chat ID:
   ```bash
   curl https://api.telegram.org/bot<TOKEN>/getUpdates
   ```
   Look for `result[0].message.chat.id`. Paste into `.env` as
   `TELEGRAM_CHAT_ID`. Or message [@userinfobot](https://t.me/userinfobot)
   to get it without a curl.
6. Restart the listener:
   ```bash
   docker compose restart listener
   ```

The listener will register `/hunt`, `/status`, and `/help` with
Telegram automatically (`setMyCommands`), so your chat input will
autocomplete them.

**Authorization:** the listener only responds to messages from the
configured `TELEGRAM_CHAT_ID`. Anyone else who DMs the bot is logged
and ignored. Don't share your bot's username with strangers — they
can't trigger hunts but they can flood your bot's update queue.

---

## Operations

### Watching it run

```bash
# All services, last 50 lines each
docker compose logs --tail=50

# Live tail just the agent (cron output)
docker compose logs -f agent

# Live tail the listener
docker compose logs -f listener
```

### Tracking spend / activity

```bash
# Last 10 hunts
docker compose exec db psql -U dearmnyc -d dearmnyc -c \
  "SELECT started_at, finished_at - started_at AS dur, new_listings, scored, notified, error
   FROM run_log ORDER BY id DESC LIMIT 10;"

# Total Gemini calls and notifications
docker compose exec db psql -U dearmnyc -d dearmnyc -c \
  "SELECT COUNT(*) AS runs, SUM(scored) AS gemini_calls, SUM(notified) AS notifications
   FROM run_log;"

# Top scoring listings ever
docker compose exec db psql -U dearmnyc -d dearmnyc -c \
  "SELECT score, address, price_cents/100 AS price, url
   FROM listings WHERE score IS NOT NULL ORDER BY score DESC LIMIT 20;"
```

### Triggering a manual hunt

Three ways, in order of convenience:

```bash
# 1. From your phone
DM the bot "hunt for me"

# 2. From your terminal
docker compose run --rm agent python -m src.main

# 3. By restarting the agent (cron will fire on next :00 / :25 / :50)
docker compose restart agent
```

### Editing the rubric in production

```bash
# Quick way: edit seed/seed.sql, re-run init (idempotent)
vim seed/seed.sql
docker compose run --rm --build init

# One-liner way: direct SQL
docker compose exec db psql -U dearmnyc -d dearmnyc \
  -c "UPDATE preferences SET rubric = \$\$...new text...\$\$, updated_at = NOW() WHERE id = 1;"
```

If you want existing low-scoring listings re-scored under the new
rubric:

```sql
UPDATE listings
SET scored_at = NULL, score = NULL, rationale = NULL,
    deal_flags = NULL, notified_at = NULL
WHERE listing_id LIKE 'ohana/%' AND score < 7;
```

The next hunt will re-score them.

---

## Backup

The Postgres data lives in the `dbdata` Docker volume. Back up with
`pg_dump`:

```bash
docker compose exec db pg_dump -U dearmnyc dearmnyc > backup.sql
```

Restore:

```bash
docker compose exec -T db psql -U dearmnyc -d dearmnyc < backup.sql
```

For automated nightly backups, add a cron job on the host that runs
`pg_dump` and rotates files. The DB is small (under 100MB even with
months of history), so daily full dumps are fine.

---

## Rotating API keys

You should rotate keys after any leak (chat transcripts, screen
shares, accidental commits). The process for each:

**Telegram bot token**
1. `/revoke` in @BotFather → fresh token
2. Update `TELEGRAM_BOT_TOKEN` in `.env`
3. `docker compose restart listener agent`

**Gemini API key**
1. Revoke the old key in [aistudio.google.com](https://aistudio.google.com/apikey)
2. Create a new one
3. Update `GEMINI_API_KEY` in `.env`
4. `docker compose restart agent listener`

**Parallel API key (if used)**
1. Rotate in your Parallel dashboard
2. Update `PARALLEL_API_KEY` in `.env`
3. `docker compose restart agent`

**Postgres password**
1. Connect into the DB and `ALTER USER dearmnyc WITH PASSWORD '<new>';`
2. Update `POSTGRES_PASSWORD` in `.env`
3. `docker compose down && docker compose up -d` (the new password takes
   effect on the next container start because `DATABASE_URL` is
   constructed from compose env vars)

---

## Monitoring the lock

If hunts seem to stop firing for more than 30 minutes, check whether a
stale advisory lock is held:

```sql
SELECT pid, NOW() - query_start AS dur
FROM pg_stat_activity
WHERE pid IN (SELECT pid FROM pg_locks WHERE locktype='advisory' AND objid=727271);
```

If something's been holding it for >5 min and there's no active hunt
running, terminate it:

```sql
SELECT pg_terminate_backend(pid)
FROM pg_locks WHERE locktype='advisory' AND objid=727271;
```

This is rare with the TCP keepalives in place — Postgres reaps dead
connections in ~60s — but it's the recovery path if it happens.

---

## Scaling beyond one user

The default config supports one user (one Telegram chat, one rubric).
Common upgrades:

- **Multi-tenant**: add a `chat_id` foreign key to `preferences` and
  `listings`. Each user gets their own rubric. The listener routes by
  `update.message.chat.id`.
- **Multi-city**: each city is a separate set of saved searches plus a
  rubric variant. The schema supports this today; just add rows.
- **Higher cron cadence**: edit `crontab` (`*/5 * * * *` for every 5
  min). Watch your Gemini bill.
- **Webhook instead of long-polling**: Telegram supports webhook mode
  for high-volume bots. Requires a public HTTPS URL. Not necessary
  unless you're running for many users.
