# Contributing to Dearm

Thanks for considering a contribution. The project is small and the bar for
adding code is straightforward: it should make the agent better at its job
without making the codebase harder to read.

---

## What's most useful right now

| Area | Status | Good first issue? |
|---|---|---|
| **New scrapers** (Furnished Finder, AirBnB monthly, Listings Project, etc.) | wide open | yes |
| **Cost / token logging** for Gemini calls | not done | yes |
| **Web dashboard** for browsing scored listings | not done | medium |
| **Multi-tenant rubrics** (so 2 users on one bot get different scores) | not done | hard |
| **Slack / Discord** notifiers parallel to Telegram | not done | yes |
| **Tests** — there are none yet, contributions welcome | not done | yes |

If your idea isn't on the list, open an issue first to chat about scope.

---

## Local setup

```bash
git clone <your-fork-url>
cd DearmNYCApartment
cp .env.example .env                # fill in keys (see README quickstart)
cp seed/seed.example.sql seed/seed.sql   # personalize your rubric / searches

docker compose up --build -d         # starts db, init, agent, listener
docker compose logs -f listener      # watch the bot come online
```

To trigger a manual hunt for development:

```bash
docker compose run --rm agent python -m src.main
```

To probe a scraper backend in isolation (no DB writes):

```bash
docker compose run --rm agent python -m scripts.probe_scraper
```

---

## Adding a new scraper

The scraper interface is two methods:

```python
class MyScraper:
    polite_delay_s = 1.0           # seconds between calls

    def fetch_search(self, url: str) -> list[Listing]: ...
    def fetch_detail(self, url: str) -> dict: ...

    def __enter__(self): return self
    def __exit__(self, *_): self.close()
```

Then register it in `src/scraper.py::get_scraper()`:

```python
if "myhost.com" in search_url:
    from .scraper_myhost import MyScraper
    return MyScraper()
```

Add a saved search row pointing at the host and you're done. See
[docs/scrapers.md](docs/scrapers.md) for the long version.

---

## Code style

- Python 3.12. Type hints on public functions. No `pyproject.toml` formatter
  config yet — keep it readable, that's the bar.
- No comments that just restate the code. Add a `# Why:` comment when the
  reason would surprise a future reader (incident, undocumented quirk, etc.).
- Docstrings on each module explaining what it does. Single line for trivial
  modules, paragraph for orchestrators / scrapers / domain models.
- One module = one responsibility. If a file approaches 400 lines it's
  probably time to split.

---

## Pull requests

- Branch from `main`. Squash-merge expected.
- One feature or fix per PR. Keep diffs reviewable.
- For non-trivial changes, open an issue first so we can agree on direction
  before you write code.
- If you change the rubric structure or DB schema, update
  `docs/rubric.md` / `migrations/` together with the code.

---

## Releases

There aren't formal releases yet — the project follows the latest commit on
`main`. If interest grows we'll cut tagged releases (semver).

---

## Code of conduct

Be kind. The goal is finding people apartments faster, not winning internet
arguments.
