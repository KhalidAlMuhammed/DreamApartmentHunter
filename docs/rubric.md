# The rubric

The rubric is the single most important file in this project. It's the
natural-language definition of what "a good apartment" means to you,
and it's the only thing the LLM reads when deciding whether to ping you.

This page explains how the rubric works, how to write a good one, and
walks through a real listing being scored end-to-end.

---

## Where it lives

Not in code. Not in env vars. **In Postgres**, in a single row of the
`preferences` table:

```sql
SELECT rubric FROM preferences WHERE id = 1;
```

The rubric is loaded fresh on every score call, so editing it takes
effect immediately:

```bash
docker compose exec db psql -U dearmnyc -d dearmnyc \
  -c "UPDATE preferences SET rubric = \$\$...new text...\$\$, updated_at = NOW() WHERE id = 1;"
```

No restart, no rebuild, no redeploy.

The starter rubric in `seed/seed.example.sql` is what gets loaded on
first init, and serves as the reference for what a well-structured
rubric looks like. Edit your `seed/seed.sql` and re-run `init` to
update it idempotently:

```bash
docker compose run --rm --build init
```

---

## Anatomy

A good rubric has six sections, in this order:

```
1. Goal statement     – what the tenant is hunting for
2. Interpretation     – how to read the data source's quirks
3. HARD GATES         – conditions that cap the score at <=4
4. PRICE BANDS        – ideal / acceptable / hard-cap ranges
5. NICE-TO-HAVES      – what pushes a score above 7
6. DEAL-BREAKERS      – conditions that cap the score at <=3
7. UPSIDE EXCEPTIONS  – when to allow a 7+ despite missing nice-to-haves
8. OUTPUT             – format reminder (score, rationale, deal_flags)
```

Each section's job:

| Section | What it controls |
|---|---|
| Goal statement | Sets the persona and the time horizon (e.g. "summer 2026 3-month sublet") |
| Interpretation rules | Defensive — handles the source's missing fields, ambiguities, default behaviors |
| Hard gates | Anything that should reject a listing outright. Cap at 3. |
| Price bands | Tiered scoring by budget. Ideal / acceptable / cap. |
| Nice-to-haves | Soft signals that bump scores up |
| Deal-breakers | Specific red flags (bedbugs, basement, etc.) |
| Upside exceptions | Lets a slightly-flawed listing still hit 7+ if it has a unique strength |
| Output | Reminds the model of the JSON shape it must return |

---

## Hard gates: the most important lines you'll write

A "hard gate" tells the model: **regardless of how nice the apartment
sounds, if X is true, cap the score at 3.** This is what stops the LLM
from getting talked into a charming-but-wrong listing.

Pattern:

```
HARD GATES (cap at 3 if violated):
- Monthly rent > $8,000.
- Listing is a private room in a shared apartment, not a full apartment.
- Total bedrooms < 2.
- Lease window does NOT overlap with summer (June, July, August).
- Not in an acceptable neighborhood (see below).
```

Each gate should be concrete and verifiable from the listing data. Don't
write fuzzy gates like "must feel like a real apartment" — the model
will rationalize anything past that. Instead:

- Numerical thresholds: `> $8,000`, `< 2`, `<3 min walk`
- Categorical exclusions: a list of forbidden neighborhoods
- Structural facts: "private room" vs "entire home"
- Date logic: "lease overlaps summer"

---

## Interpretation rules

Every data source has quirks. The interpretation section is where you
patch them so the gates actually fire correctly.

Example from the bundled rubric:

```
INTERPRETATION RULES FOR OHANA DATA:
- City "Queens" on Ohana means Long Island City BY DEFAULT (Ohana's
  Queens inventory clusters near the 7 train). Treat "Queens" as
  LIC-near-7 unless the title explicitly names another neighborhood.
- City "Brooklyn" on Ohana: cap at 5 without an explicit neighborhood.
- Date ranges without a year: assume the next future occurrence.
```

Without these, Gemini was capping a perfect 9/10 LIC apartment at 3
because the data source had `city: "Queens"` and the rubric said
"LIC ONLY if explicitly named."

Lesson: **the rubric is a contract between you and the data**. When the
data is fuzzy, write explicit interpretation rules.

---

## Price bands

```
- $0 to $6,000: ideal band; full rubric applies.
- $6,001 to $8,000: acceptable but cap soft-score at 8 unless exceptional.
- Above $8,000: hard gate, cap at 3.
```

Three tiers because reality is tiered. The model needs to know that
$5,500 in your sweet spot is different from $7,800 at the top, and that
$8,001 is qualitatively a deal-breaker — not just a few dollars over.

Most users want at least two bands (ideal, acceptable). Three is the
minimum for fine-grained scoring without a price-elasticity formula.

---

## Nice-to-haves vs deal-breakers

**Nice-to-haves** are positive signals. Each one missing should drop the
score by ~0.5–1 point but not crash it. List 8-12 things you actually
care about. Don't pad — every one you add dilutes the others.

**Deal-breakers** are negative signals that warrant a cap-at-3, alongside
a `deal_flag` that lets the user understand why. Example deal-breakers:

```
- Multiple recent bedbug reports for the address
- Management company has a slumlord pattern in reviews
- No real windows in the bedroom
- Walk-up above 4th floor with no elevator
```

A `deal_flags` array is part of the output schema. It's how the model
tells you "I rejected this for these specific reasons" and lets you
spot-check whether the rubric is firing as expected.

---

## Upside exceptions

Most rubrics over-penalize. An apartment that misses laundry but is
3 minutes from the subway and $1,500 under budget is still worth a tour.

```
UPSIDE EXCEPTIONS (push to 7+ even with one missing nice-to-have):
- Unusually close to subway (<3 min walk)
- Unusually under price band (>20% below the ceiling)
- Lease window perfectly matches your target window

NOTE: The full-apartment, 2BR-min, and neighborhood gates are
NON-NEGOTIABLE. No upside exception applies to those.
```

The negative `NOTE:` line is critical. Without it, the model will
discover that "Greenwich Village 2BR" + "$1,500 under budget" = upside
exception and start scoring private rooms a 7. Tell the model
explicitly which gates can be bent and which can't.

---

## A worked example

Listing as it arrives at the score phase:

```json
{
  "url": "https://liveohana.ai/listing/spacious-2b1b-in-upper-west-side",
  "title": "Spacious 2B1B in Upper West Side",
  "address": "67 W 107th St, New York, NY 10025, USA",
  "neighborhood": "Upper West Side",
  "price_per_month_usd": 3947,
  "bedrooms": 2,
  "bathrooms": 1,
  "description": "[full host description...] Available June 1 to August 31...",
  "enrichment": {
    "geocoded": { "lat": 40.802, "lon": -73.964 },
    "crime": { "total": 12, "by_severity": { "MISDEMEANOR": 8, "VIOLATION": 4 } }
  }
}
```

Rubric prompt + this listing → Gemini → JSON response:

```json
{
  "score": 9,
  "rationale": "This 2-bedroom full apartment in the Upper West Side is priced at $3,947/mo, well below the ideal-band ceiling, and the lease window from June 1 to August 31 perfectly covers the summer 2026 period. The address is 4 blocks from the 1 train at 110th and within walking distance of Central Park. Description mentions in-unit laundry and elevator.",
  "deal_flags": ["no-dishwasher-mention"]
}
```

Walking through the score:

- ✅ **Hard gates pass**: $3,947 < $8,000, neighborhood is UWS
  (acceptable), 2 bedrooms, lease covers summer.
- ✅ **Price band**: $3,947 is in the ideal band ($0–$6,000) and
  significantly below ceiling — qualifies for the upside exception
  ("unusually under price band").
- ✅ **Nice-to-haves**: laundry, elevator mentioned. No dishwasher
  mention → flagged.
- ✅ **No deal-breakers fired.**

Score lands at 9 (one point off perfect because the listing is silent on
a few amenities). Inline notify fires. User gets pinged in Telegram.

---

## Iterating on your rubric

When a hunt produces unexpected scores:

```sql
-- See what got rejected and why
SELECT score, rationale, deal_flags
FROM listings
WHERE score <= 4
ORDER BY first_seen_at DESC LIMIT 10;

-- See what scored high and confirm it's actually a match
SELECT score, address, rationale, deal_flags
FROM listings
WHERE score >= 7
ORDER BY score DESC LIMIT 10;
```

If a perfect listing capped low: there's a hard gate misfiring.
Read the `rationale` carefully — Gemini almost always tells you exactly
which gate it thought was violated. Add an interpretation rule, re-seed
the rubric, optionally reset that listing's score to re-process it:

```sql
UPDATE listings
SET scored_at = NULL, score = NULL, rationale = NULL,
    deal_flags = NULL, notified_at = NULL
WHERE listing_id = 'ohana/...';
```

The next hunt re-scores it under the new rubric.

---

## Common mistakes

1. **Vague gates.** "Must be a nice apartment" → useless. "Listing
   photos appear heavily edited or wide-angle distorted" → actionable.

2. **Conflicting rules.** If your interpretation says "treat Queens as
   LIC" and your hard gate says "LIC must be explicitly named", the
   model will pick the conservative reading and reject everything. Make
   sure rules don't contradict each other.

3. **Too many nice-to-haves.** 30 nice-to-haves becomes noise. Pick
   8–12 that genuinely move you, and let the rest go.

4. **No upside exception note.** Without explicit negative carve-outs,
   the model will eventually find a creative way to bend a hard gate.

5. **Forgetting the output schema.** End the rubric with a block
   reminding the model what to return. The structured-output schema
   enforces the JSON shape, but the rubric tells the model what
   *content* should go in each field.
