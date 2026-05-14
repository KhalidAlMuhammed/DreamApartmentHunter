"""LLM scorer.

Sends each (rubric, listing) pair to gemini-3-flash-preview with a strict
JSON response schema, returning a Score(value 1-10, rationale, deal_flags).
The rubric lives in Postgres (preferences.rubric) and is hot-editable — no
redeploy needed.
"""
import json
import logging
from typing import Any

from google import genai
from google.genai import types
from tenacity import retry, stop_after_attempt, wait_exponential_jitter

from .models import Score

log = logging.getLogger(__name__)


SYSTEM_PROMPT = """You are an apartment-hunting analyst for an NYC tenant.

You will receive a rubric describing the tenant's preferences, plus a listing
with enrichment data (neighborhood crime stats from NYC Open Data, Reddit
mentions of the address/neighborhood, and listing facts).

Score the apartment 1-10 against the rubric:
- 9-10: rare gem, jump on it
- 7-8: strong match, worth booking a tour
- 5-6: lukewarm, only if nothing better
- 1-4: skip

Ground every claim in concrete fields. If a fact is missing, say so rather than
guessing. Apply upside exceptions explicitly when invoked. List concrete
deal_flags as short strings (e.g. "above-budget", "bedbug-thread-2024",
"no-laundry-mention").

Respond with strict JSON: {"score": int 1-10, "rationale": "...", "deal_flags": [...]}."""


_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "score": {"type": "integer", "minimum": 1, "maximum": 10},
        "rationale": {"type": "string"},
        "deal_flags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["score", "rationale", "deal_flags"],
}


class Scorer:
    def __init__(self, api_key: str, model: str):
        self._client = genai.Client(api_key=api_key)
        self._model = model

    @retry(stop=stop_after_attempt(3), wait=wait_exponential_jitter(initial=2, max=15))
    def score(self, rubric: str, listing: dict[str, Any]) -> Score:
        user_prompt = _build_user_prompt(rubric, listing)
        resp = self._client.models.generate_content(
            model=self._model,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                temperature=0.2,
                response_mime_type="application/json",
                response_schema=_RESPONSE_SCHEMA,
            ),
        )
        payload = json.loads(resp.text)
        return Score(
            value=int(payload["score"]),
            rationale=str(payload["rationale"]),
            deal_flags=[str(x) for x in payload.get("deal_flags") or []],
        )


def _build_user_prompt(rubric: str, listing: dict[str, Any]) -> str:
    listing_view = {
        "url": listing.get("url"),
        "title": listing.get("title"),
        "address": listing.get("address"),
        "neighborhood": listing.get("neighborhood"),
        "price_per_month_usd": (listing.get("price_cents") or 0) // 100 or None,
        "bedrooms": _num(listing.get("bedrooms")),
        "bathrooms": _num(listing.get("bathrooms")),
        "sqft": listing.get("sqft"),
        "description": listing.get("description") or "",
        "enrichment": listing.get("enrichment") or {},
    }
    return (
        "TENANT RUBRIC:\n"
        f"{rubric.strip()}\n\n"
        "LISTING:\n"
        f"{json.dumps(listing_view, indent=2, default=str)}\n\n"
        "Return the JSON object only."
    )


def _num(v: Any) -> float | int | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if f.is_integer() else f
