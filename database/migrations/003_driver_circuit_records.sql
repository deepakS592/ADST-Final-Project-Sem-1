CREATE TABLE IF NOT EXISTS driver_aliases (
    driver_id TEXT NOT NULL REFERENCES drivers(driver_id),
    alias TEXT NOT NULL,
    alias_type TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY(driver_id, alias, alias_type)
);
CREATE TABLE IF NOT EXISTS driver_standings (
    season INTEGER NOT NULL, round INTEGER NOT NULL,
    driver_id TEXT NOT NULL REFERENCES drivers(driver_id),
    position INTEGER, points REAL, wins INTEGER, source TEXT NOT NULL,
    PRIMARY KEY(season, round, driver_id)
);
CREATE TABLE IF NOT EXISTS constructor_standings (
    season INTEGER NOT NULL, round INTEGER NOT NULL,
    constructor_id TEXT NOT NULL REFERENCES constructors(constructor_id),
    position INTEGER, points REAL, wins INTEGER, source TEXT NOT NULL,
    PRIMARY KEY(season, round, constructor_id)
);
CREATE TABLE IF NOT EXISTS circuit_layouts (
    layout_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE REFERENCES events(event_id),
    circuit_key TEXT NOT NULL,
    season INTEGER NOT NULL,
    round INTEGER NOT NULL,
    layout_name TEXT,
    geometry_json TEXT NOT NULL,
    turns_json TEXT NOT NULL,
    svg_content TEXT NOT NULL,
    source TEXT NOT NULL,
    source_url TEXT,
    license_note TEXT NOT NULL,
    created_at_utc TEXT NOT NULL
);
