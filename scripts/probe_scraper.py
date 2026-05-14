"""One-off probe to inspect what a scraper backend returns for the first
saved search. Useful when adding or debugging a backend.

Usage (with docker compose stack up):

    docker compose run --rm agent python -m scripts.probe_scraper

The script honors the same DATABASE_URL / PARALLEL_API_KEY / etc. env vars
as the main pipeline. It does NOT write to the database.
"""
import json
import sys

import httpx

from src import db
from src.config import Config, setup_logging
from src.scraper import get_scraper


def main() -> int:
    cfg = Config.from_env()
    setup_logging(cfg.log_level)
    db.init_pool(cfg.database_url)

    searches = db.get_saved_searches()
    if not searches:
        print("No saved searches in DB.", file=sys.stderr)
        return 1
    target = searches[0]
    print(f"=== Saved search: {target['name']}")
    print(f"=== URL:         {target['url']}\n")

    scraper = get_scraper(cfg, search_url=target["url"])
    print(f"=== Backend: {type(scraper).__name__}\n")

    try:
        with scraper:
            listings = scraper.fetch_search(target["url"])
    except (httpx.HTTPError, Exception) as e:
        print(f"FETCH FAILED: {type(e).__name__}: {e}", file=sys.stderr)
        return 2

    print(f"=== Found {len(listings)} listings (showing first 10):\n")
    for i, l in enumerate(listings[:10], 1):
        print(f"--- [{i}] ---")
        print(json.dumps({
            "listing_id": l.listing_id,
            "url": l.url,
            "title": l.title,
            "address": l.address,
            "neighborhood": l.neighborhood,
            "price": l.price_dollars,
            "beds": l.bedrooms,
            "baths": l.bathrooms,
            "movein": (l.raw or {}).get("movein"),
            "moveout": (l.raw or {}).get("moveout"),
        }, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
