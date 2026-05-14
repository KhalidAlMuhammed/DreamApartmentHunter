"""Ohana scraper that hits Bubble.io's Data API directly.

Ohana is a Bubble.io app, and Bubble apps expose their data at
`/api/1.1/obj/<type>` with a constraint-based filter syntax. This is way
better than scraping the SPA's markdown:
  - Real listing URL slug (Slug field)
  - Real street address with lat/lng (address_geographic_address)
  - Real lease dates as ISO strings (move_in_available_date / move_out_date_date)
  - Real price as a number (price_number / total_rent_number)
  - Real status (status_option_listing_status = "Live" for active listings)
  - Real type ("Entire home" / "Private room" / "Shared room")
  - Long description (long_description_text)
  - Pagination via cursor

The saved_searches URL for this scraper looks like:
    https://liveohana.ai/api/1.1/obj/listing?city=New%20York&min_beds=2
The query string is parsed for filter knobs; the actual API call uses Bubble's
JSON `constraints` parameter.
"""
from __future__ import annotations

import json
import logging
import urllib.parse
from typing import Any

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential_jitter

from .models import Listing

log = logging.getLogger(__name__)

API_BASE = "https://liveohana.ai/api/1.1/obj/listing"


class OhanaBubbleScraper:
    """Hits Ohana's Bubble.io Data API. Returns rich, structured Listings."""

    polite_delay_s = 0.5

    def __init__(self, page_size: int = 100, max_pages: int = 5, timeout: float = 30.0):
        self._client = httpx.Client(
            timeout=timeout,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; DearmNYC/1.0)",
                "Accept": "application/json",
            },
        )
        self._page_size = page_size
        self._max_pages = max_pages

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "OhanaBubbleScraper":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def fetch_search(self, search_url: str) -> list[Listing]:
        """search_url is the saved_searches.url; we parse its query string for
        filter knobs (city, min_beds, max_price, ...) and ignore the rest."""
        knobs = _parse_knobs(search_url)
        constraints = _build_constraints(knobs)

        all_results: list[dict[str, Any]] = []
        cursor = 0
        for _ in range(self._max_pages):
            batch = self._fetch_page(constraints, cursor=cursor)
            results = batch.get("response", {}).get("results", [])
            if not results:
                break
            all_results.extend(results)
            remaining = batch.get("response", {}).get("remaining") or 0
            cursor += len(results)
            if remaining == 0 or len(results) < self._page_size:
                break

        log.info(
            "ohana-api scrape: %d listings (constraints: %s)",
            len(all_results), constraints,
        )
        return [_to_listing(r) for r in all_results if _is_keepable(r)]

    @retry(stop=stop_after_attempt(3), wait=wait_exponential_jitter(initial=2, max=15))
    def _fetch_page(self, constraints: list[dict[str, Any]], cursor: int) -> dict[str, Any]:
        qs = urllib.parse.urlencode({
            "constraints": json.dumps(constraints, separators=(",", ":")),
            "limit": self._page_size,
            "cursor": cursor,
            "sort_field": "Modified Date",
            "descending": "true",
        })
        r = self._client.get(f"{API_BASE}?{qs}")
        if r.status_code >= 400:
            log.warning("ohana-api %s: %s", r.status_code, r.text[:300])
        r.raise_for_status()
        return r.json()

    def fetch_detail(self, url: str) -> dict[str, Any]:
        # We already have everything from search — no detail fetch needed.
        return {}


def _parse_knobs(search_url: str) -> dict[str, str]:
    parts = urllib.parse.urlsplit(search_url)
    return dict(urllib.parse.parse_qsl(parts.query))


def _build_constraints(knobs: dict[str, str]) -> list[dict[str, Any]]:
    constraints: list[dict[str, Any]] = [
        # Always require Live (rules out Draft / Deactivated / Deleted).
        {"key": "status_option_listing_status", "constraint_type": "equals", "value": "Live"},
        # Always require Entire home (no rooms / shared rooms).
        {"key": "type_of_place_option_type_of_place", "constraint_type": "equals", "value": "Entire home"},
    ]
    if cities := knobs.get("city"):
        # Bubble API doesn't support OR — so we issue one constraint per call.
        # For a multi-city use case we'd need multiple saved_searches.
        # Comma-separated single-word values get joined as-is.
        constraints.append({
            "key": "city_name_text",
            "constraint_type": "equals",
            "value": cities,
        })
    if min_beds := knobs.get("min_beds"):
        # Bubble only supports "greater than" for numbers, so >=N becomes >(N-1).
        constraints.append({
            "key": "number_beds_number",
            "constraint_type": "greater than",
            "value": int(min_beds) - 1,
        })
    if max_price := knobs.get("max_price"):
        constraints.append({
            "key": "price_number",
            "constraint_type": "less than",
            "value": int(max_price) + 1,
        })
    return constraints


def _is_keepable(r: dict[str, Any]) -> bool:
    """Sanity gate before we hand it off — don't waste downstream cycles on
    listings missing the basics."""
    return bool(r.get("Slug")) and bool(r.get("title_text"))


def _to_listing(r: dict[str, Any]) -> Listing:
    slug = r["Slug"]
    addr_geo = r.get("address_geographic_address") or {}
    nbhd_geo = r.get("neighborhood_geographic_address") or {}
    address = addr_geo.get("address")
    neighborhood = nbhd_geo.get("address") or r.get("city_name_text")
    price = r.get("price_number") or r.get("total_rent_number") or r.get("min_rent_number")
    price_cents = int(round(price * 100)) if isinstance(price, (int, float)) else None
    movein = (r.get("move_in_available_date") or "")[:10] or None
    moveout = (r.get("move_out_date_date") or "")[:10] or None

    description = _build_description(r, movein, moveout)

    return Listing(
        listing_id=f"ohana/{slug}",
        url=f"https://liveohana.ai/listing/{slug}",
        title=r.get("title_text") or slug,
        address=address,
        neighborhood=neighborhood,
        price_cents=price_cents,
        bedrooms=_to_float(r.get("number_beds_number")),
        bathrooms=_to_float(r.get("number_baths_number")),
        latitude=_to_float(addr_geo.get("lat") or r.get("address_lat_number")),
        longitude=_to_float(addr_geo.get("lng") or r.get("address_long_number")),
        description=description,
        raw={
            "source": "ohana-api",
            "movein": movein,
            "moveout": moveout,
            "type_of_place": r.get("type_of_place_option_type_of_place"),
            "property_type": r.get("property_type_option_property_type0"),
            "lease_type": r.get("lease_type_option_os_lease_type"),
            "furnished": r.get("furnished_status_option_os_furnished_status"),
            "min_stay_months": r.get("min_stay_in_months_number") or r.get("minimunstay_number"),
            "pet_policy": r.get("pet_policy_option_os_pet_policy"),
            "date_published": (r.get("date_published_date") or "")[:10] or None,
        },
    )


def _build_description(r: dict[str, Any], movein: str | None, moveout: str | None) -> str:
    parts: list[str] = []
    if t := r.get("title_text"):
        parts.append(t)
    addr = (r.get("address_geographic_address") or {}).get("address")
    if addr:
        parts.append(f"Address: {addr}")
    if nbhd := (r.get("neighborhood_geographic_address") or {}).get("address"):
        parts.append(f"Neighborhood: {nbhd}")
    if movein and moveout:
        parts.append(f"Available: {movein} to {moveout}")
    if (price := r.get("price_number")) is not None:
        parts.append(f"Price: ${price:,.2f}/month")
    if beds := r.get("number_beds_number"):
        parts.append(f"Bedrooms: {beds}")
    if baths := r.get("number_baths_number"):
        parts.append(f"Bathrooms: {baths}")
    if t := r.get("type_of_place_option_type_of_place"):
        parts.append(f"Type: {t}")
    if p := r.get("property_type_option_property_type0"):
        parts.append(f"Property type: {p}")
    if l := r.get("lease_type_option_os_lease_type"):
        parts.append(f"Lease type: {l}")
    if f := r.get("furnished_status_option_os_furnished_status"):
        parts.append(f"Furnished: {f}")
    if m := r.get("min_stay_in_months_number"):
        parts.append(f"Minimum stay: {m} months")
    if p := r.get("pet_policy_option_os_pet_policy"):
        parts.append(f"Pet policy: {p}")
    if pub := r.get("date_published_date"):
        parts.append(f"Posted: {pub[:10]}")
    if long := r.get("long_description_text"):
        parts.append(f"\nHost description:\n{long}")
    return "\n".join(parts)


def _to_float(v: Any) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None
