"""Free public-data enrichment.

For each new listing we attach two signals before scoring:
  * geocode      — OSM Nominatim turns the address into (lat, lon)
  * crime        — NYC Open Data SODA query for NYPD complaints within 300m

Reddit search was previously included but removed — too rate-limited to be
useful, and the LLM's read of the host description is a better signal anyway.
"""
import logging
import math
import time
from typing import Any
from urllib.parse import quote_plus

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential_jitter

log = logging.getLogger(__name__)

NOMINATIM = "https://nominatim.openstreetmap.org/search"
NYC_COMPLAINTS = "https://data.cityofnewyork.us/resource/5uac-w243.json"  # NYPD complaints YTD
REDDIT_SEARCH = "https://www.reddit.com/search.json"


class Enricher:
    """Pulls free public-data signals: geocoding, NYPD complaints, Reddit mentions."""

    def __init__(self, user_agent: str, reddit_user_agent: str, timeout: float = 15.0):
        self._client = httpx.Client(
            timeout=timeout,
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            follow_redirects=True,
        )
        self._reddit_ua = reddit_user_agent

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "Enricher":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def enrich(self, listing: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        lat = listing.get("latitude")
        lon = listing.get("longitude")
        addr = listing.get("address")

        if (lat is None or lon is None) and addr:
            geo = self._geocode(addr)
            if geo:
                lat, lon = geo
                out["geocoded"] = {"lat": lat, "lon": lon}

        if lat is not None and lon is not None:
            out["crime"] = self._crime_summary(lat, lon, radius_m=300)

        # Reddit search disabled — too rate-limited and noisy for the use case.
        return out

    @retry(stop=stop_after_attempt(3), wait=wait_exponential_jitter(initial=1, max=8))
    def _geocode(self, address: str) -> tuple[float, float] | None:
        time.sleep(1.0)  # Nominatim asks for <=1 req/sec
        r = self._client.get(
            NOMINATIM,
            params={"q": f"{address}, New York, NY", "format": "json", "limit": 1},
        )
        r.raise_for_status()
        rows = r.json()
        if not rows:
            return None
        return float(rows[0]["lat"]), float(rows[0]["lon"])

    @retry(stop=stop_after_attempt(3), wait=wait_exponential_jitter(initial=1, max=8))
    def _crime_summary(self, lat: float, lon: float, radius_m: int) -> dict[str, Any]:
        # SODA $where supports within_circle(location, lat, lon, meters)
        where = f"within_circle(lat_lon, {lat}, {lon}, {radius_m})"
        try:
            r = self._client.get(
                NYC_COMPLAINTS,
                params={
                    "$where": where,
                    "$select": "ofns_desc, law_cat_cd, cmplnt_fr_dt",
                    "$limit": "200",
                },
            )
            r.raise_for_status()
            rows = r.json()
        except httpx.HTTPError as e:
            log.warning("crime fetch failed: %s", e)
            return {"error": str(e)}

        by_severity: dict[str, int] = {}
        by_offense: dict[str, int] = {}
        for row in rows:
            sev = (row.get("law_cat_cd") or "UNK").upper()
            by_severity[sev] = by_severity.get(sev, 0) + 1
            ofn = (row.get("ofns_desc") or "UNKNOWN").upper()
            by_offense[ofn] = by_offense.get(ofn, 0) + 1
        top_offenses = sorted(by_offense.items(), key=lambda kv: -kv[1])[:5]
        return {
            "radius_m": radius_m,
            "total": len(rows),
            "by_severity": by_severity,
            "top_offenses": [{"offense": k, "count": v} for k, v in top_offenses],
        }

    @retry(stop=stop_after_attempt(3), wait=wait_exponential_jitter(initial=1, max=8))
    def _reddit_mentions(self, queries: list[str]) -> list[dict[str, Any]]:
        hits: list[dict[str, Any]] = []
        for q in queries:
            time.sleep(1.0)
            try:
                r = self._client.get(
                    REDDIT_SEARCH,
                    params={"q": q, "limit": 5, "sort": "relevance", "t": "year"},
                    headers={"User-Agent": self._reddit_ua},
                )
                r.raise_for_status()
                data = r.json()
            except httpx.HTTPError as e:
                log.warning("reddit search %r failed: %s", q, e)
                continue
            for child in (data.get("data") or {}).get("children", []) or []:
                d = child.get("data", {})
                hits.append({
                    "query": q,
                    "title": d.get("title"),
                    "subreddit": d.get("subreddit"),
                    "score": d.get("score"),
                    "url": "https://reddit.com" + d.get("permalink", ""),
                    "selftext_excerpt": (d.get("selftext") or "")[:400],
                })
        return hits

    def _building_search_terms(self, listing: dict[str, Any]) -> list[str]:
        return _reddit_queries(listing)


def _reddit_queries(listing: dict[str, Any]) -> list[str]:
    out: list[str] = []
    addr = listing.get("address")
    if addr:
        out.append(f'"{addr}"')
        # Drop apt #, e.g. "123 Smith St #4B" -> "123 Smith St"
        base = addr.split("#")[0].strip().rstrip(",")
        if base and base != addr:
            out.append(f'"{base}"')
        out.append(f'{addr} bedbug')
        out.append(f'{addr} review')
    if neighborhood := listing.get("neighborhood"):
        out.append(f"{neighborhood} apartment review")
    return out[:5]


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    R = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))
