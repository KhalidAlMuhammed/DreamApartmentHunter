# Scrapers

Dearm's value is in the rubric and the notification flow — but it's
useless without a steady supply of listings. This page covers the
scraper interface, the three built-in backends, and how to add a new
one in about 30 lines of code.

---

## The interface

Every scraper backend is a class with two methods and a polite-delay
constant:

```python
class MyScraper:
    polite_delay_s = 1.0

    def fetch_search(self, url: str) -> list[Listing]:
        """Return all listings from a search/index URL."""
        ...

    def fetch_detail(self, url: str) -> dict:
        """Return extra fields for a single listing URL.
        Return {} if you have nothing to add."""
        ...

    def __enter__(self): return self
    def __exit__(self, *_): self.close()
```

The contract:

- `fetch_search` is the workhorse. Given a saved-search URL, return a
  list of [`Listing`](../src/models.py) objects. Each must have a
  unique `listing_id`.
- `fetch_detail` is optional. If your `fetch_search` already returns a
  rich description, just `return {}`. Otherwise, fetch a per-listing
  detail page and return `{"description": "..."}`.
- `__enter__` / `__exit__` exist so the orchestrator can use
  `with scraper:` to ensure HTTP clients close cleanly.

---

## Built-in backends

### `OhanaBubbleScraper` — the gold-standard pattern

**File:** `src/scraper_ohana_api.py`
**Use it for:** Bubble.io-built sites (Ohana, many indie marketplaces)
**Cost:** Free

Ohana is a [Bubble.io](https://bubble.io) app. Bubble apps expose a
public Data API at `/api/1.1/obj/<type>` that returns structured JSON
of every record matching a constraint set:

```
GET https://liveohana.ai/api/1.1/obj/listing
  ?constraints=[{"key":"city_name_text","constraint_type":"equals","value":"New York"},
                {"key":"number_beds_number","constraint_type":"greater than","value":1}]
  &limit=100
  &cursor=0
  &sort_field=Modified%20Date
  &descending=true
```

The response includes `Slug`, `title_text`, `address_geographic_address`
(with lat/lng), `move_in_available_date`, `move_out_date_date`,
`number_beds_number`, `long_description_text`, etc. — 139 fields per
record. We map the ones we need into a `Listing` and skip
`fetch_detail` entirely.

The scraper parses query-string knobs from the saved-search URL:

```
https://liveohana.ai/api/1.1/obj/listing?city=New%20York&min_beds=2&max_price=8000
                                          ─────────────  ──────────  ─────────────
                                          ↓              ↓           ↓
                                          city_name_text greater     less than
                                          equals         than (-1)   (+1)
```

This pattern (Bubble Data API → no-code site) works for any Bubble app
where the developer didn't restrict the public Data API. Worth
checking before writing a markdown scraper for any new site.

### `ParallelExtractScraper` — for JS-rendered sites with anti-bot

**File:** `src/scraper_parallel.py`
**Use it for:** StreetEasy, Zillow, anywhere with PerimeterX / Cloudflare
**Cost:** ~$0.005 per call ([parallel.ai](https://parallel.ai), $80 free)

Some sites — StreetEasy is the canonical example — sit behind aggressive
anti-bot protection that detects datacenter IPs in seconds. Direct httpx
gets you a captcha; even a real Chromium often gets challenged from a
VPS.

[Parallel Extract][parallel] is a managed extraction API that runs a
real browser, handles fingerprinting and proxy rotation, and returns
LLM-friendly markdown of the page:

```python
r = httpx.post(
    "https://api.parallel.ai/v1/extract",
    headers={"x-api-key": api_key},
    json={
        "urls": [search_url],
        "objective": "List every rental listing on this page...",
        "advanced_settings": {"full_content": True},
    },
)
markdown = r.json()["results"][0]["full_content"]
```

The scraper then regex-parses the markdown for listing links. Brittle
to layout changes, but better than rolling your own browser.

The scraper dispatches by URL host so the same client can handle
multiple sites:

```python
def fetch_search(self, search_url):
    markdown = self._extract(search_url, _objective_for(search_url))
    parser = _parser_for(search_url)   # streeteasy, ohana-sublet, ohana-search
    return list(parser(markdown))
```

[parallel]: https://parallel.ai

### `StreetEasyScraper` — direct httpx fallback

**File:** `src/scraper.py`
**Use it for:** Local development, testing parser logic, or sites without anti-bot
**Cost:** Free

Tries to fetch the search URL with a realistic User-Agent, then parses
StreetEasy's embedded `__NEXT_DATA__` JSON or HTML cards. Works fine
from a residential IP for low volume. Will get challenged from a server
IP at any nontrivial volume.

Useful as the fallback when no other backend is configured, or for
prototyping a parser before paying for Parallel.

---

## Adding a new backend in ~30 lines

Suppose you want to scrape a hypothetical `furnishedfinder.com`. You'd
write `src/scraper_furnishedfinder.py`:

```python
"""Scraper for furnishedfinder.com via direct API calls."""
import httpx
from .models import Listing


class FurnishedFinderScraper:
    polite_delay_s = 0.5

    def __init__(self, timeout: float = 30.0):
        self._client = httpx.Client(
            timeout=timeout,
            headers={"User-Agent": "Mozilla/5.0 (compatible; DearmNYC/1.0)"},
        )

    def close(self): self._client.close()
    def __enter__(self): return self
    def __exit__(self, *_): self.close()

    def fetch_search(self, search_url: str) -> list[Listing]:
        # Implementation depends on the site. For example:
        # 1. Translate search_url into the site's API call
        # 2. Loop pagination
        # 3. Map each record into a Listing
        r = self._client.get(search_url)
        r.raise_for_status()
        listings = []
        for record in r.json()["results"]:
            listings.append(Listing(
                listing_id=f"furnishedfinder/{record['id']}",
                url=f"https://furnishedfinder.com/listing/{record['id']}",
                title=record["title"],
                address=record["address"],
                price_cents=int(record["monthly_rate"]) * 100,
                bedrooms=record["bedrooms"],
                bathrooms=record["bathrooms"],
                description=record["description"],
                raw={"source": "furnishedfinder"},
            ))
        return listings

    def fetch_detail(self, url: str) -> dict:
        # If fetch_search returned a full description, no detail needed
        return {}
```

Then register it in `src/scraper.py::get_scraper()`:

```python
def get_scraper(cfg, search_url=None):
    if search_url and "furnishedfinder.com" in search_url:
        from .scraper_furnishedfinder import FurnishedFinderScraper
        log.info("scraper backend: furnishedfinder")
        return FurnishedFinderScraper()
    if search_url and "liveohana.ai/api/" in search_url:
        ...
    ...
```

Add a saved-search row pointing at your new backend's URL pattern, and
run a hunt — the rest of the pipeline (enrich, score, notify) doesn't
care which backend produced the listings.

---

## Listing-id design

The `listing_id` field is the dedup key — the system never re-analyzes
the same `listing_id` twice. Choose it carefully:

- **Prefer the source's stable URL slug** (e.g.
  `ohana/spacious-2b1b-in-upper-west-side`). Slugs survive site
  redesigns better than numeric IDs.
- **Namespace by source** (`ohana/...`, `streeteasy/...`,
  `furnishedfinder/...`) so different sources never collide.
- **Avoid synthesizing** from mutable fields like price or dates. If
  the host edits the price, your synthesized ID changes and you'll
  re-analyze the same listing as if it were new.

If a source genuinely has no stable identifier (some markdown-only
SPAs), synthesize from the most stable signals you have (host name +
city + bedrooms). Document this in the scraper module so future you
knows why duplicates might appear.

---

## Polite scraping

The `polite_delay_s` attribute is honored by `scrape_all` between
saved-search calls. Default is 1 second. Adjust per backend:

- Free public APIs (Bubble Data API, NYC Open Data): 0.5–1s is fine
- Sites with explicit rate limits: respect them (Reddit was 1 req/s)
- Sites without explicit limits but visible human traffic: 2–5s

Beyond delay, every scraper should:

- Use a **realistic User-Agent** that identifies the project
- Include `tenacity` retries with exponential backoff and jitter
- Handle `429` and `5xx` responses gracefully (log + skip, don't crash)

---

## When NOT to write a new scraper

Before writing code, check:

1. **Does the site have a public JSON API?** Bubble apps almost always
   do (`/api/1.1/obj/<type>`). Webflow, Framer, and other no-code
   platforms often do. Inspect the network tab in your browser.
2. **Does the site have an RSS feed?** Some still do. They're
   trivially scrape-able.
3. **Is there an existing dataset on Kaggle / HuggingFace / city open
   data portal?** New York City publishes a lot of housing data.

Only when all three fail is it time to write a markdown / HTML
scraper. And in that case, prefer Parallel Extract over rolling your
own headless browser — the maintenance burden of a Playwright
deployment is real.
