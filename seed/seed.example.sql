-- ============================================================================
-- seed.example.sql
-- ============================================================================
-- Copy this to seed/seed.sql and edit it to your taste:
--
--     cp seed/seed.example.sql seed/seed.sql
--
-- Then apply by running:
--
--     docker compose run --rm --build init
--
-- Two things live here:
--   1. saved_searches  — the source URLs the agent scrapes every cron tick
--   2. preferences     — the natural-language rubric the LLM scores against
--
-- See docs/rubric.md for a deep dive on the scoring rubric — and how to bend
-- it without breaking it.
-- ============================================================================

-- ----- Saved searches ------------------------------------------------------
-- DELETE-then-INSERT so this file is the source of truth — re-running init
-- replaces the entire set with whatever's in this file.

DELETE FROM saved_searches;

INSERT INTO saved_searches (name, url) VALUES
  -- Ohana is built on Bubble.io, whose Data API is public and structured.
  -- The /api/1.1/obj/listing endpoint returns real slugs, addresses, dates,
  -- prices, and descriptions — far better than scraping the SPA's markdown.
  -- Bubble's API doesn't OR over fields, so we issue one search per city.
  --
  -- Knobs in the query string (parsed by src/scraper_ohana_api.py):
  --   city=<name>         exact match against city_name_text
  --   min_beds=<int>      lower bound on number_beds_number (Ohana caps at 4+)
  --   max_price=<int>     upper bound on monthly rent (USD)
  --
  -- Add or remove rows here for the cities you care about.
  ('Ohana Manhattan 2BR Live',
   'https://liveohana.ai/api/1.1/obj/listing?city=New%20York&min_beds=2&max_price=8000'),
  ('Ohana Queens 2BR Live',
   'https://liveohana.ai/api/1.1/obj/listing?city=Queens&min_beds=2&max_price=8000'),
  ('Ohana Brooklyn 2BR Live',
   'https://liveohana.ai/api/1.1/obj/listing?city=Brooklyn&min_beds=2&max_price=8000');

-- ----- Scoring rubric ------------------------------------------------------
-- This is the single most important file in the project. The LLM reads this
-- verbatim every score call. Be specific about hard gates, deal-breakers, and
-- exceptions. Vague rubrics produce vague scores.
--
-- Rules of thumb:
--   * Hard gates first — anything that should cap a score at <=4 goes here.
--   * Then nice-to-haves and deal-breakers.
--   * Tell the model when to BE CAUTIOUS vs when to give the benefit of the doubt.
--   * Document the OUTPUT shape last so it doesn't get lost.

INSERT INTO preferences (id, rubric) VALUES (1, $rubric$
You are scoring NYC short-term sublets on Ohana (liveohana.ai) for a tenant
looking for a SUMMER ~3-month lease. Score 1-10.

Ohana is a furnished-sublet marketplace, so EVERY listing here is already
short-term/mid-term (30 days to 12 months) and furnished. You do NOT need to
gate on "is this a sublet?" — but you DO need to verify lease window, full
apartment vs private room, neighborhood, beds, and price.

INTERPRETATION RULES FOR OHANA DATA:
- City "Queens" on Ohana means Long Island City BY DEFAULT (Ohana's NYC
  Queens inventory clusters near the 7 / E / M / G corridor for interns and
  students). Treat "Queens" as LIC-near-7 unless the title or description
  EXPLICITLY names a different Queens neighborhood (Astoria, Flushing,
  Sunnyside, Forest Hills, Jackson Heights, etc.). If explicitly otherwise:
  cap at 4.
- City "Brooklyn" on Ohana: without an explicit neighborhood it could be
  anywhere. Cap at 5.
- City "New York" on Ohana means Manhattan. Without an explicit neighborhood,
  cap at 5. If a Manhattan neighborhood is mentioned, apply the rules below.
- City "Jersey City" / "Hoboken" / "Bronx" / "Staten Island": cap at 3.
- Date ranges without a year: assume the next future occurrence.

HARD GATES (cap at 3 if violated):
- Monthly rent > $8,000.
- Listing is a private room or shared apartment, not a full apartment.
- Total bedrooms < 2. Exception: a 1BR + windowed home office can score up to
  7 if explicitly described that way.
- Lease window does NOT overlap with summer (June, July, August).
- Not in an acceptable neighborhood (see below).

ACCEPTABLE NEIGHBORHOODS:

Manhattan:
- Upper West Side
- Midtown West, Hell's Kitchen, Clinton
- Downtown Manhattan WEST/CENTER ONLY:
    West Village, Greenwich Village, SoHo, NoHo, Tribeca,
    Financial District, Battery Park City
  EXPLICITLY EXCLUDED (cap at 3):
    Chinatown, Lower East Side, East Village, Two Bridges,
    anywhere east of Bowery / Lafayette downtown.

Queens:
- Long Island City (and Ohana "Queens" defaults here per the rules above).
- Other named Queens neighborhoods: cap at 4.

Brooklyn:
- Downtown Brooklyn near a 2-train station: full rubric.
- Other named Brooklyn neighborhoods: cap at 4.

PRICE BANDS:
- $0 to $6,000: ideal band; full rubric applies.
- $6,001 to $8,000: acceptable but cap soft-score at 8 unless the apartment is
  exceptional value (e.g. unusually large, doorman+gym+laundry).
- Above $8,000: hard gate, cap at 3.

NICE-TO-HAVES (push score up; missing one is fine for 7+):
- Posted today or yesterday on Ohana
- Move-in flexibility ("flexible move-in")
- Full month coverage of June, July, AND August
- In-unit laundry, or laundry on the same floor
- Elevator (matters more above the 4th floor)
- Doorman / 24-7 staffed lobby
- Gym in building
- Outdoor space (private or shared)
- Real (not staged) photos showing actual light
- Dishwasher
- Pet-friendly (small dog)

DEAL-BREAKERS (cap at 3 and add to deal_flags):
- Private room or shared apartment (also a hard gate above)
- Listing photos appear heavily edited / wide-angle distorted
- No real windows in the bedroom, basement / cellar unit
- Walk-up above 4th floor with no elevator
- Block has notable recent serious crime (assault/robbery clusters)
- Negative reviews of the host on the platform

UPSIDE EXCEPTIONS (push to 7+ even with one missing nice-to-have):
- Lease window perfectly matches June-August
- Unusually close to subway (<3 min walk)
- Unusually under price band (>20% below the band ceiling)
NOTE: The full-apartment requirement, the 2BR-minimum requirement, and the
neighborhood requirements are NON-NEGOTIABLE. No upside exception applies.

OUTPUT:
- score: integer 1-10
- rationale: 2-3 sentences grounded in concrete facts from the listing
  (price, neighborhood, nearest subway and walk time, move-in/out dates,
  bedroom count, full-apartment vs room, key amenities, any deal-breakers).
- deal_flags: list of short kebab-case strings (e.g. "above-budget",
  "private-room-only", "fewer-than-2-bed", "summer-window-unclear",
  "east-of-bowery", "lic-far-from-7", "no-laundry-mention").
$rubric$)
ON CONFLICT (id) DO UPDATE
  SET rubric = EXCLUDED.rubric, updated_at = NOW();
