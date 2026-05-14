# Security Policy

## Reporting a vulnerability

If you find a security issue — leaked secrets in a default config,
SSRF in the scraper, SQL injection, anything that could be used to
hurt a user — please **do not open a public issue**.

Email the maintainer directly with subject `[security] dearm:`. A
description, reproduction steps, and impact are appreciated. You'll get
a response within 7 days.

We don't have a bounty program, but we'll credit you (with permission)
in the fix commit and mention you in the next release notes.

---

## Threat model

What this project assumes:

- **The host running the agent is trusted.** The Postgres password,
  the Gemini API key, and the Telegram bot token all live on the
  host's filesystem. If the host is compromised, all three are
  exposed.
- **The Telegram chat ID is the auth boundary.** The listener only
  accepts commands from `TELEGRAM_CHAT_ID`. Other users can DM the
  bot but get logged-and-ignored.
- **Scraping targets are public sites.** We don't bypass auth, login
  walls, or paywalls. We hit public-facing search endpoints and
  public APIs (Ohana's Bubble Data API is documented as a public
  feature of the platform).
- **The user is the only consumer.** This is a single-tenant tool.
  There's no multi-user permission model.

What this project does NOT defend against:

- A compromised host. Encrypt your VPS disk if you care.
- A leaked Telegram token. Anyone with the token can read the bot's
  message history. Rotate via @BotFather if leaked.
- Prompt injection in a listing description that tries to manipulate
  Gemini's score. The scorer uses structured-output mode so the model
  must return a valid `{score, rationale, deal_flags}` object — but
  the rationale text can still contain attacker-controlled prose.
  Don't act on a Telegram card without opening the listing yourself.
- ML model errors. The score is a recommendation, not a guarantee.
  Always tour before signing.

---

## Known sharp edges

- **`.env` and `seed/seed.sql`** are gitignored. Don't commit them.
  The `.gitignore` is the only thing standing between you and a
  credential leak.
- **Postgres advisory locks** are per-connection. Killing the
  listener mid-hunt can orphan the lock for ~60 seconds (until TCP
  keepalive reaps the dead connection). Re-running a hunt during
  that window logs "another run is in progress; skipping".
- **Telegram bot tokens** are recoverable from container logs if
  `LOG_LEVEL=DEBUG`. Default is `INFO`, which doesn't print the
  token. Don't run `DEBUG` in production with logs going somewhere
  shared.
