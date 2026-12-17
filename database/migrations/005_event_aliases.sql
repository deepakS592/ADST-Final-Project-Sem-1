CREATE TABLE IF NOT EXISTS event_aliases (
    event_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    provider_event_id TEXT,
    alias TEXT NOT NULL,
    event_type TEXT NOT NULL DEFAULT 'GRAND_PRIX',
    source TEXT,
    PRIMARY KEY(event_id, provider, alias, event_type)
);
