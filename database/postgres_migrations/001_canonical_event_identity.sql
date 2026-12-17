-- Operator-run PostgreSQL migration. This file is deliberately outside the
-- startup migration directory. Apply only through scripts/migrate_postgres.py.
-- Additive schema only; event and observation rows are not rewritten.
CREATE TABLE IF NOT EXISTS event_aliases (
    event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    provider TEXT NOT NULL,
    provider_event_id TEXT,
    alias TEXT NOT NULL,
    event_type TEXT NOT NULL DEFAULT 'GRAND_PRIX',
    source TEXT,
    PRIMARY KEY (event_id, provider, alias, event_type)
);

CREATE INDEX IF NOT EXISTS idx_event_aliases_provider_id
    ON event_aliases(provider, provider_event_id);

CREATE TABLE IF NOT EXISTS event_merge_archive (
    archive_id BIGSERIAL PRIMARY KEY,
    table_name TEXT NOT NULL,
    old_event_id TEXT NOT NULL,
    canonical_event_id TEXT NOT NULL REFERENCES events(event_id),
    row_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_event_merge_archive_canonical
    ON event_merge_archive(canonical_event_id);

CREATE UNIQUE INDEX IF NOT EXISTS uq_events_season_round
    ON events(season, round);
