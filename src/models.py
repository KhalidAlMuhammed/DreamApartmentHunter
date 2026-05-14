"""Domain types passed between pipeline phases.

Listing is the contract every scraper backend produces. Score is what the
LLM returns. Both are plain dataclasses — no validation, no ORM, the DB
layer takes care of persistence.
"""
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Listing:
    listing_id: str
    url: str
    title: str | None = None
    address: str | None = None
    neighborhood: str | None = None
    price_cents: int | None = None
    bedrooms: float | None = None
    bathrooms: float | None = None
    sqft: int | None = None
    latitude: float | None = None
    longitude: float | None = None
    description: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def price_dollars(self) -> int | None:
        return None if self.price_cents is None else self.price_cents // 100


@dataclass
class Score:
    value: int
    rationale: str
    deal_flags: list[str]
