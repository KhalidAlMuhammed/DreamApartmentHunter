"""Scraper backends + factory.

Every backend implements two methods:
  fetch_search(url) -> list[Listing]
  fetch_detail(url) -> dict

The factory `get_scraper(cfg, search_url)` picks the right backend per saved
search URL:
  * liveohana.ai/api/  -> OhanaBubbleScraper       (free, structured JSON)
  * (PARALLEL_API_KEY) -> ParallelExtractScraper   (paid, handles JS rendering)
  * fallback           -> StreetEasyScraper        (direct httpx, residential IP only)

See docs/scrapers.md for how to add a new source in ~30 lines.
"""
import json
import logging
import re
import time
from typing import Any, Iterable
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup
from tenacity import retry, stop_after_attempt, wait_exponential_jitter

from .models import Listing

log = logging.getLogger(__name__)

_NEXT_DATA_RE = re.compile(
    r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL
)


class StreetEasyScraper:
    polite_delay_s = 2.0

    def __init__(self, user_agent: str, timeout: float = 20.0):
        self._client = httpx.Client(
            headers={
                "User-Agent": user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
                "Cache-Control": "no-cache",
            },
            timeout=timeout,
            follow_redirects=True,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "StreetEasyScraper":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    @retry(stop=stop_after_attempt(3), wait=wait_exponential_jitter(initial=2, max=20))
    def _get(self, url: str) -> str:
        r = self._client.get(url)
        r.raise_for_status()
        return r.text

    def fetch_search(self, search_url: str) -> list[Listing]:
        html = self._get(search_url)
        listings = list(self._parse_search(html, search_url))
        log.info("scrape: %d listings from %s", len(listings), search_url)
        return listings

    def _parse_search(self, html: str, base_url: str) -> Iterable[Listing]:
        next_data = _extract_next_data(html)
        if next_data:
            yield from self._from_next_data(next_data, base_url)
            return
        yield from self._from_html(html, base_url)

    def _from_next_data(self, data: dict[str, Any], base_url: str) -> Iterable[Listing]:
        for node in _walk_for_listings(data):
            try:
                yield _listing_from_node(node, base_url)
            except (KeyError, TypeError, ValueError) as e:
                log.debug("skip node: %s", e)

    def _from_html(self, html: str, base_url: str) -> Iterable[Listing]:
        soup = BeautifulSoup(html, "lxml")
        for card in soup.select("[data-testid='listing-card'], li.searchCardList--listItem, article.searchCard"):
            link = card.select_one("a[href*='/rental/'], a[href*='/building/']")
            if not link or not link.get("href"):
                continue
            url = urljoin(base_url, link["href"])
            listing_id = _id_from_url(url)
            if not listing_id:
                continue
            price = _parse_price(card.get_text(" ", strip=True))
            title = link.get_text(" ", strip=True) or None
            yield Listing(
                listing_id=listing_id,
                url=url,
                title=title,
                price_cents=price,
                raw={"source": "html"},
            )

    def fetch_detail(self, url: str) -> dict[str, Any]:
        try:
            html = self._get(url)
        except httpx.HTTPError as e:
            log.warning("detail fetch failed %s: %s", url, e)
            return {}
        next_data = _extract_next_data(html)
        if next_data:
            return _flatten_detail(next_data)
        soup = BeautifulSoup(html, "lxml")
        meta = soup.find("meta", attrs={"name": "description"})
        return {"description": meta["content"] if meta and meta.get("content") else None}


def _extract_next_data(html: str) -> dict[str, Any] | None:
    m = _NEXT_DATA_RE.search(html)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return None


def _walk_for_listings(obj: Any) -> Iterable[dict[str, Any]]:
    """Yield dicts that look like listing records anywhere in the tree."""
    if isinstance(obj, dict):
        keys = obj.keys()
        if any(k in keys for k in ("listingId", "rental_id", "id")) and any(
            k in keys for k in ("price", "askingPrice", "monthlyRent")
        ):
            yield obj
        for v in obj.values():
            yield from _walk_for_listings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_for_listings(v)


def _listing_from_node(node: dict[str, Any], base_url: str) -> Listing:
    lid = str(node.get("listingId") or node.get("rental_id") or node.get("id"))
    url = node.get("url") or node.get("urlPath") or node.get("permalink")
    if url and not url.startswith("http"):
        url = urljoin(base_url, url)
    if not url:
        url = urljoin(base_url, f"/rental/{lid}")
    price = node.get("price") or node.get("askingPrice") or node.get("monthlyRent")
    price_cents = int(price) * 100 if isinstance(price, (int, float)) else None
    addr = node.get("address") or node.get("displayAddress")
    if isinstance(addr, dict):
        addr = addr.get("street") or addr.get("displayAddress")
    return Listing(
        listing_id=lid,
        url=url,
        title=node.get("title") or node.get("displayAddress") or addr,
        address=addr,
        neighborhood=(node.get("neighborhood") or {}).get("name")
            if isinstance(node.get("neighborhood"), dict)
            else node.get("neighborhood"),
        price_cents=price_cents,
        bedrooms=_to_float(node.get("bedrooms") or node.get("beds")),
        bathrooms=_to_float(node.get("bathrooms") or node.get("baths")),
        sqft=_to_int(node.get("sqft") or node.get("squareFootage")),
        latitude=_to_float((node.get("location") or {}).get("latitude") if isinstance(node.get("location"), dict) else node.get("latitude")),
        longitude=_to_float((node.get("location") or {}).get("longitude") if isinstance(node.get("location"), dict) else node.get("longitude")),
        description=node.get("description"),
        raw={"source": "next_data"},
    )


def _flatten_detail(data: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for node in _walk_for_listings(data):
        for k in ("description", "amenities", "buildingName", "managementCompany",
                  "listedAt", "noFee", "laundry", "petPolicy", "floorplans"):
            if k in node and k not in out:
                out[k] = node[k]
    return out


_PRICE_RE = re.compile(r"\$([\d,]+)")


def _parse_price(text: str) -> int | None:
    m = _PRICE_RE.search(text)
    if not m:
        return None
    return int(m.group(1).replace(",", "")) * 100


_ID_RE = re.compile(r"/(?:rental|building)/(\d+)")


def _id_from_url(url: str) -> str | None:
    m = _ID_RE.search(url)
    return m.group(1) if m else None


def _to_float(v: Any) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _to_int(v: Any) -> int | None:
    try:
        return None if v is None else int(v)
    except (TypeError, ValueError):
        return None


def scrape_all(searches: list[dict[str, Any]], cfg: Any) -> list[Listing]:
    """Run each saved search against the right scraper backend for its URL."""
    out: list[Listing] = []
    seen: set[str] = set()
    for search in searches:
        scraper = get_scraper(cfg, search_url=search["url"])
        try:
            with scraper:
                results = scraper.fetch_search(search["url"])
        except Exception as e:
            log.warning("search %s failed: %s", search.get("name"), e)
            continue
        for l in results:
            if l.listing_id in seen:
                continue
            seen.add(l.listing_id)
            out.append(l)
        time.sleep(getattr(scraper, "polite_delay_s", 1.0))
    return out


def get_scraper(cfg: Any, search_url: str | None = None) -> Any:
    """Pick scraper backend.

    Order of preference per saved-search URL:
      1. Ohana Bubble Data API   (saved_searches.url contains 'liveohana.ai/api/')
      2. Parallel Extract        (PARALLEL_API_KEY is set)
      3. Direct httpx StreetEasy (fallback)
    """
    if search_url and "liveohana.ai/api/" in search_url:
        from .scraper_ohana_api import OhanaBubbleScraper
        log.info("scraper backend: ohana-bubble-api")
        return OhanaBubbleScraper()
    if getattr(cfg, "parallel_api_key", None):
        from .scraper_parallel import ParallelExtractScraper
        log.info("scraper backend: parallel-extract")
        return ParallelExtractScraper(api_key=cfg.parallel_api_key)
    log.info("scraper backend: direct (httpx + __NEXT_DATA__)")
    return StreetEasyScraper(user_agent=cfg.user_agent)
