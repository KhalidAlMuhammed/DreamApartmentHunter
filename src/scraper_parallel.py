"""Parallel Extract scraper.

Hits POST https://api.parallel.ai/v1/extract with a URL + objective, parses
the returned markdown for listing links, and returns Listing objects. Used
when StreetEasy or another JS-rendered site needs a managed browser/proxy.

Site-specific parsing dispatches by URL host — currently StreetEasy and the
older Ohana /sublet and /search pages.
"""
import logging
import re
from typing import Any, Iterable

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential_jitter

from .models import Listing

log = logging.getLogger(__name__)

EXTRACT_URL = "https://api.parallel.ai/v1/extract"

_LISTING_LINK_RE = re.compile(
    r'https?://(?:www\.)?streeteasy\.com/'
    r'(?P<path>(?:rental/\d+|building/[a-z0-9][a-z0-9\-]+/[a-z0-9][a-z0-9\-]*))'
    r'(?:\?[^\s\)\]"\']*)?',
    re.IGNORECASE,
)
# Backwards alias kept for the test_scrape import path
_RENTAL_LINK_RE = _LISTING_LINK_RE

# Ohana listing patterns (markdown format from /sublet/<city>):
#   [Host's room/apartment in City](https://liveohana.ai/listing/<slug>)
#   $X,XXX/mo
#   bed 2
#   shower 1
_OHANA_LINK_RE = re.compile(
    r'\[(?P<title>[^\]]{1,200})\]'
    r'\((?P<url>https?://(?:www\.)?liveohana\.ai/listing/[^\)\s]+)\)',
    re.IGNORECASE,
)
_OHANA_PRICE_RE = re.compile(r'\$\s*([\d,]+)\s*/\s*mo', re.IGNORECASE)
_OHANA_BEDS_RE = re.compile(r'\bbed\s+(\d+(?:\.\d+)?|studio)\b', re.IGNORECASE)
_OHANA_BATHS_RE = re.compile(r'\bshower\s+(\d+(?:\.\d+)?)\b', re.IGNORECASE)
_OHANA_POSTED_RE = re.compile(r'Posted\s+(today|yesterday|\d+\s+days?\s+ago)', re.IGNORECASE)

# Ohana /search/<query> markdown is structured differently — no markdown links,
# but includes explicit lease date ranges. Each listing has the title pattern
# "<Host>'s <type> in <City>" followed by the date range, price, beds, baths.
_OHANA_SEARCH_TITLE_RE = re.compile(
    r"(?P<title>"
    r"(?P<host>[A-Z][A-Za-z0-9'\.\- ]{0,40}?)"
    r"'s\s+(?P<kind>apartment|rooms|room)\s+in\s+"
    r"(?P<city>New York|Brooklyn|Queens|Bronx|Manhattan|Jersey City|Long Island City|Staten Island|Hoboken)"
    r")",
    re.IGNORECASE,
)
_OHANA_SEARCH_DATERANGE_RE = re.compile(
    r"(?P<start>\b(?:Now|flex|[A-Z][a-z]{2}\s+\d{1,2}))\s*[-–]\s*"
    r"(?P<end>\b(?:flex|[A-Z][a-z]{2}\s+\d{1,2}))",
    re.IGNORECASE,
)
_PRICE_RE = re.compile(r"\$([\d,]+)")
_BEDS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:bed|br)s?\b", re.IGNORECASE)
_BATHS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:bath|ba)s?\b", re.IGNORECASE)
_SQFT_RE = re.compile(r"([\d,]{3,})\s*(?:sq\.?\s*ft|sqft)\b", re.IGNORECASE)
_MD_LINK_RE = re.compile(r"\[([^\]]{1,160})\]\(([^\)]+)\)")


class ParallelExtractScraper:
    """Scraper backed by https://api.parallel.ai/v1/extract."""

    polite_delay_s = 0.5

    def __init__(self, api_key: str, timeout: float = 90.0):
        self._client = httpx.Client(
            timeout=timeout,
            headers={"x-api-key": api_key, "Content-Type": "application/json"},
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "ParallelExtractScraper":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    @retry(stop=stop_after_attempt(3), wait=wait_exponential_jitter(initial=2, max=20))
    def _extract(
        self,
        urls: list[str],
        objective: str,
        full_content: bool = True,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "urls": urls,
            "objective": objective,
            "advanced_settings": {"full_content": full_content},
        }
        r = self._client.post(EXTRACT_URL, json=body)
        if r.status_code >= 400:
            log.warning("parallel extract %s -> %s: %s", urls[0], r.status_code, r.text[:300])
        r.raise_for_status()
        return r.json()

    def fetch_search(self, search_url: str) -> list[Listing]:
        objective = _objective_for(search_url, "search")
        data = self._extract([search_url], objective=objective)
        for err in data.get("errors") or []:
            log.warning("parallel error for %s: %s", err.get("url"), err.get("error_type"))
        listings: list[Listing] = []
        for result in data.get("results") or []:
            text = _result_text(result)
            listings.extend(_parser_for(search_url)(text))
        log.info("parallel scrape: %d listings from %s", len(listings), search_url)
        return listings

    def fetch_detail(self, url: str) -> dict[str, Any]:
        objective = _objective_for(url, "detail")
        try:
            data = self._extract([url], objective=objective)
        except httpx.HTTPError as e:
            log.warning("parallel detail fetch failed %s: %s", url, e)
            return {}
        results = data.get("results") or []
        if not results:
            return {}
        text = _result_text(results[0])
        return {
            "description": text or None,
            "title": results[0].get("title"),
            "publish_date": results[0].get("publish_date"),
        }


def _site_of(url: str) -> str:
    if "liveohana.ai" in url:
        return "ohana"
    if "streeteasy.com" in url:
        return "streeteasy"
    return "unknown"


def _parser_for(url: str):
    site = _site_of(url)
    if site == "ohana":
        if "/search/" in url:
            return _parse_ohana_search_listings
        return _parse_ohana_listings
    return _parse_listings  # streeteasy default


def _objective_for(url: str, kind: str) -> str:
    site = _site_of(url)
    if site == "ohana" and "/search/" in url and kind == "search":
        return (
            "List every furnished sublet on this Ohana search results page. "
            "For each preserve EXACTLY this layout, one block per listing: "
            "the optional 'Posted today/yesterday/N days ago' marker, the title "
            "in the form '<Host>'s apartment/room/rooms in <City>', the date range "
            "(e.g. 'May 14 - Aug 20' or 'Now - Jul 31' or 'Sep 1 - flex'), the "
            "monthly price like '$5,526/mo', the literal word 'bed' followed by "
            "the count (or 'Studio'), and the literal word 'shower' followed by "
            "the count. Do not summarize."
        )
    if site == "ohana" and kind == "search":
        return (
            "List every furnished sublet listing on this Ohana search results page. "
            "For each: capture the listing URL (looks like /listing/<slug>), the monthly "
            "price, the title with neighborhood, the bedroom and bathroom counts, and "
            "whether the listing was 'Posted today' or 'Posted yesterday' or older. "
            "Preserve the original markdown link format `[title](url)`."
        )
    if site == "ohana" and kind == "detail":
        return (
            "Extract the full Ohana sublet listing: complete description, exact "
            "neighborhood and address, total bedrooms and bathrooms, monthly price and "
            "any deposit, available move-in date and move-out date, total lease length "
            "in months, whether the entire apartment or just a private room is offered, "
            "furnished status, amenities (in-unit laundry, dishwasher, elevator, doorman, "
            "gym, outdoor space), pet policy, host name, and any flagged issues."
        )
    if kind == "search":
        return (
            "List every rental listing on this StreetEasy search results page. "
            "For each: capture the listing URL (looks like /rental/<numeric-id>), "
            "the monthly price, the address, the neighborhood, and bedroom/bathroom counts."
        )
    return (
        "Extract the full apartment listing: complete description, all amenities "
        "(in-unit laundry, dishwasher, elevator, doorman, gym, outdoor space), "
        "broker fee policy, pet policy, building name, management company, "
        "lease term length, floor, exposure, and any flagged issues."
    )


def _result_text(result: dict[str, Any]) -> str:
    if full := result.get("full_content"):
        return full
    return "\n\n".join(result.get("excerpts") or [])


def _parse_listings(markdown: str) -> Iterable[Listing]:
    """Pull listing links out of the Extract markdown.

    StreetEasy uses two URL shapes:
      /rental/<numeric-id>                       (older)
      /building/<building-slug>/<unit>           (current default)
    Both uniquely identify a listing; we use the lowercased path as listing_id.
    """
    seen: dict[str, Listing] = {}
    for m in _LISTING_LINK_RE.finditer(markdown):
        path = m.group("path").lower()
        if path in seen:
            continue
        url = f"https://streeteasy.com/{path}"
        # Only scan FORWARD for price/beds/baths — the previous listing's
        # context bleeds in if we look backward, especially the page-level
        # "Max $X" filter that sits before the first card.
        ctx = markdown[m.end() : min(len(markdown), m.end() + 500)]
        title = _link_text_for(markdown, m, path)
        seen[path] = Listing(
            listing_id=path,
            url=url,
            title=title,
            address=title,
            price_cents=_first_price_cents(ctx),
            bedrooms=_first_float(_BEDS_RE, ctx),
            bathrooms=_first_float(_BATHS_RE, ctx),
            sqft=_first_int(_SQFT_RE, ctx),
            raw={"source": "parallel"},
        )
    yield from seen.values()


def _link_text_for(markdown: str, match: re.Match, lid: str) -> str | None:
    """If the URL is in a markdown [text](url) link, return the text."""
    window_start = max(0, match.start() - 250)
    window = markdown[window_start : match.end() + 1]
    needle = lid.lower()
    for m in _MD_LINK_RE.finditer(window):
        if needle in m.group(2).lower():
            return m.group(1).strip()
    return None


def _first_price_cents(text: str) -> int | None:
    for m in _PRICE_RE.finditer(text):
        try:
            v = int(m.group(1).replace(",", ""))
        except ValueError:
            continue
        if 800 <= v <= 50000:  # filter out obvious non-rents like "$1,000,000"
            return v * 100
    return None


def _first_float(regex: re.Pattern[str], text: str) -> float | None:
    m = regex.search(text)
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def _first_int(regex: re.Pattern[str], text: str) -> int | None:
    m = regex.search(text)
    if not m:
        return None
    try:
        return int(m.group(1).replace(",", ""))
    except ValueError:
        return None


def _parse_ohana_listings(markdown: str) -> Iterable[Listing]:
    """Parse Ohana /sublet/<city> listings from Parallel Extract markdown."""
    seen: dict[str, Listing] = {}
    for m in _OHANA_LINK_RE.finditer(markdown):
        url = m.group("url").split("?")[0].rstrip("/")
        try:
            slug = url.rsplit("/listing/", 1)[1]
        except IndexError:
            continue
        listing_id = f"ohana/{slug}".lower()
        if listing_id in seen:
            continue
        title = m.group("title").strip()
        # Structured "$X/mo / bed N / shower N" block sits AFTER the link.
        ctx = markdown[m.end() : min(len(markdown), m.end() + 600)]
        seen[listing_id] = Listing(
            listing_id=listing_id,
            url=url,
            title=title,
            address=title,
            price_cents=_ohana_price_cents(ctx),
            bedrooms=_ohana_beds(ctx),
            bathrooms=_first_float(_OHANA_BATHS_RE, ctx),
            raw={
                "source": "ohana",
                "posted": _ohana_posted(markdown, m.start()),
            },
        )
    yield from seen.values()


def _ohana_price_cents(text: str) -> int | None:
    m = _OHANA_PRICE_RE.search(text)
    if not m:
        return None
    try:
        v = int(m.group(1).replace(",", ""))
    except ValueError:
        return None
    if 200 <= v <= 50000:
        return v * 100
    return None


def _ohana_beds(text: str) -> float | None:
    m = _OHANA_BEDS_RE.search(text)
    if not m:
        return None
    v = m.group(1).strip().lower()
    if v == "studio":
        return 0.0
    try:
        return float(v)
    except ValueError:
        return None


def _ohana_posted(markdown: str, link_start: int) -> str | None:
    # The "Posted today/yesterday" marker sits BEFORE the link in Ohana's layout.
    window_start = max(0, link_start - 250)
    window = markdown[window_start:link_start]
    m = _OHANA_POSTED_RE.search(window)
    return m.group(0) if m else None


def _parse_ohana_search_listings(markdown: str) -> Iterable[Listing]:
    """Parse Ohana /search/<city> listings — non-linked plain text, but
    includes explicit lease dates and 'Posted X' markers.

    listing_id is synthesized from host + city + date range + price + beds so
    the same listing dedupes across runs.
    """
    seen: dict[str, Listing] = {}
    for m in _OHANA_SEARCH_TITLE_RE.finditer(markdown):
        title = m.group("title").strip()
        host = m.group("host").strip()
        kind = m.group("kind").lower()
        city = m.group("city").strip()
        # Forward window: dates + price + beds + baths usually within 250 chars.
        ctx = markdown[m.end() : min(len(markdown), m.end() + 350)]
        dates = _ohana_date_range(ctx)
        price_cents = _ohana_price_cents(ctx)
        bedrooms = _ohana_beds(ctx)
        bathrooms = _first_float(_OHANA_BATHS_RE, ctx)
        posted = _ohana_posted(markdown, m.start())

        # Synthetic stable id — same posting renders same id every run.
        slug_parts = [
            _slugify(host),
            _slugify(kind),
            _slugify(city),
            _slugify(dates or "no-dates"),
            str(price_cents or "no-price"),
            str(bedrooms if bedrooms is not None else "no-beds"),
        ]
        listing_id = "ohana-search/" + "-".join(slug_parts)
        if listing_id in seen:
            continue

        # Build a description Gemini can score on, using the structured fields
        # we already have (no detail-page fetch needed for this endpoint).
        desc_parts: list[str] = []
        if posted:
            desc_parts.append(posted)
        desc_parts.append(title)
        if dates:
            desc_parts.append(f"Available: {dates}")
        if price_cents:
            desc_parts.append(f"${price_cents // 100:,}/mo")
        beds_str = "Studio" if bedrooms == 0 else (str(int(bedrooms)) if bedrooms else "?")
        desc_parts.append(f"{beds_str} bed, {bathrooms or '?'} bath")
        desc_parts.append(f"Listing type: {kind} (full apartment if 'apartment'; private room if 'room' or 'rooms').")
        description = ". ".join(desc_parts)

        # Ohana's /search markdown doesn't expose per-listing URLs (JS buttons).
        # Best fallback: link to a search-by-host query that filters to ~24 results
        # including this listing. Better than the generic NYC search page.
        from urllib.parse import quote
        host_url = f"https://liveohana.ai/search/{quote(host)}"
        seen[listing_id] = Listing(
            listing_id=listing_id,
            url=host_url,
            title=title,
            address=f"{title} (Ohana)",
            neighborhood=city,
            price_cents=price_cents,
            bedrooms=bedrooms,
            bathrooms=bathrooms,
            description=description,
            raw={
                "source": "ohana-search",
                "host": host,
                "kind": kind,
                "city": city,
                "dates": dates,
                "posted": posted,
            },
        )
    yield from seen.values()


def _ohana_date_range(text: str) -> str | None:
    m = _OHANA_SEARCH_DATERANGE_RE.search(text)
    if not m:
        return None
    return f"{m.group('start')} - {m.group('end')}"


def _slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-") or "x"
