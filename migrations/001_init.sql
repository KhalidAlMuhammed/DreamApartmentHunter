CREATE TABLE IF NOT EXISTS saved_searches (
    id          SERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    url         TEXT NOT NULL UNIQUE,
    enabled     BOOLEAN NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS preferences (
    id          INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    rubric      TEXT NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS listings (
    id              SERIAL PRIMARY KEY,
    listing_id      TEXT NOT NULL UNIQUE,
    source          TEXT NOT NULL DEFAULT 'streeteasy',
    url             TEXT NOT NULL,
    title           TEXT,
    address         TEXT,
    neighborhood    TEXT,
    price_cents     BIGINT,
    bedrooms        NUMERIC(4,1),
    bathrooms       NUMERIC(4,1),
    sqft            INTEGER,
    latitude        DOUBLE PRECISION,
    longitude       DOUBLE PRECISION,
    description     TEXT,
    raw             JSONB NOT NULL DEFAULT '{}'::jsonb,
    first_seen_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    enriched_at     TIMESTAMPTZ,
    enrichment      JSONB,
    scored_at       TIMESTAMPTZ,
    score           INTEGER,
    rationale       TEXT,
    deal_flags      JSONB,
    notified_at     TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_listings_first_seen   ON listings (first_seen_at DESC);
CREATE INDEX IF NOT EXISTS idx_listings_score        ON listings (score DESC NULLS LAST);
CREATE INDEX IF NOT EXISTS idx_listings_unscored     ON listings (id) WHERE scored_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_listings_unnotified   ON listings (id) WHERE notified_at IS NULL AND score IS NOT NULL;

CREATE TABLE IF NOT EXISTS run_log (
    id              SERIAL PRIMARY KEY,
    started_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at     TIMESTAMPTZ,
    new_listings    INTEGER NOT NULL DEFAULT 0,
    enriched        INTEGER NOT NULL DEFAULT 0,
    scored          INTEGER NOT NULL DEFAULT 0,
    notified        INTEGER NOT NULL DEFAULT 0,
    error           TEXT
);
