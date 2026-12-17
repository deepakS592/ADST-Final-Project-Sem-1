PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    season INTEGER NOT NULL,
    round INTEGER NOT NULL,
    race TEXT NOT NULL,
    event_name TEXT,
    official_event_name TEXT,
    circuit TEXT,
    country TEXT,
    location TEXT,
    event_date TEXT,
    race_laps INTEGER,
    race_laps_source TEXT,
    race_laps_sample_size INTEGER,
    race_laps_confidence TEXT,
    race_laps_uncertainty TEXT,
    season_status TEXT NOT NULL DEFAULT 'historical',
    UNIQUE(season, round, race)
);

CREATE TABLE IF NOT EXISTS laps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL REFERENCES events(event_id),
    Season INTEGER NOT NULL,
    Round INTEGER,
    Race TEXT NOT NULL,
    EventName TEXT,
    OfficialEventName TEXT,
    Circuit TEXT,
    Country TEXT,
    Location TEXT,
    EventDate TEXT,
    RaceLaps INTEGER,
    Driver TEXT NOT NULL,
    DriverName TEXT,
    DriverNumber TEXT,
    Team TEXT,
    Compound TEXT NOT NULL,
    LapNumber INTEGER NOT NULL,
    TyreLife REAL,
    Stint REAL,
    LapTime REAL,
    IsAccurate TEXT,
    Deleted TEXT,
    TrackStatus TEXT,
    FreshTyre TEXT,
    PitInTime TEXT,
    PitOutTime TEXT,
    Position REAL
);

CREATE TABLE IF NOT EXISTS event_drivers (
    event_id TEXT NOT NULL REFERENCES events(event_id),
    driver_code TEXT NOT NULL,
    driver_name TEXT,
    driver_number TEXT,
    team TEXT,
    PRIMARY KEY(event_id, driver_code)
);

CREATE TABLE IF NOT EXISTS pit_transitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    season INTEGER,
    round INTEGER,
    race TEXT,
    circuit TEXT,
    team TEXT,
    driver TEXT,
    pit_lap INTEGER,
    current_lap INTEGER,
    race_laps INTEGER,
    race_progress REAL,
    previous_tyre TEXT,
    previous_tyre_age REAL,
    new_tyre TEXT,
    average_lap_time_before REAL,
    average_lap_time_after REAL
);

-- Pre-2018 source records are retained for circuit summaries only. They never
-- enter the driver's model-training or live-prediction lap query.
CREATE TABLE IF NOT EXISTS circuit_history_laps (
    event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    season INTEGER NOT NULL,
    round INTEGER NOT NULL,
    race TEXT NOT NULL,
    circuit TEXT,
    event_date TEXT,
    race_laps INTEGER,
    driver TEXT NOT NULL,
    lap_number INTEGER NOT NULL,
    lap_time REAL,
    position REAL,
    compound TEXT NOT NULL DEFAULT 'UNKNOWN',
    tyre_life REAL,
    stint INTEGER,
    source TEXT NOT NULL,
    PRIMARY KEY(event_id, driver, lap_number)
);

CREATE TABLE IF NOT EXISTS circuit_history_pit_stops (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    driver TEXT NOT NULL,
    pit_lap INTEGER NOT NULL,
    stop_number INTEGER,
    duration_seconds REAL,
    source TEXT NOT NULL,
    UNIQUE(event_id, driver, stop_number, pit_lap)
);

CREATE TABLE IF NOT EXISTS tyre_performance (
    compound TEXT PRIMARY KEY,
    data_points INTEGER,
    compound_offset REAL,
    offset_source TEXT,
    degradation_rate REAL,
    degradation_source TEXT,
    stints_used INTEGER,
    degradation_std REAL,
    r_squared REAL
);

CREATE TABLE IF NOT EXISTS tyre_degradation (
    compound TEXT NOT NULL,
    tyre_life REAL NOT NULL,
    lap_time REAL,
    PRIMARY KEY(compound, tyre_life)
);

CREATE TABLE IF NOT EXISTS weather_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT REFERENCES events(event_id),
    season INTEGER,
    race TEXT,
    circuit TEXT,
    country TEXT,
    observed_at TEXT,
    temperature REAL,
    precipitation REAL,
    rain REAL,
    precipitation_probability REAL,
    wind_speed REAL,
    wind_direction REAL,
    weather_code INTEGER,
    weather TEXT,
    condition TEXT,
    impact TEXT,
    source TEXT
);

CREATE TABLE IF NOT EXISTS weather_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL REFERENCES events(event_id),
    kind TEXT NOT NULL,
    retrieved_at TEXT NOT NULL,
    source TEXT,
    payload_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS data_quality_issues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    checked_at TEXT NOT NULL,
    issue_code TEXT NOT NULL,
    issue_count INTEGER NOT NULL,
    details TEXT
);

CREATE TABLE IF NOT EXISTS app_metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS historical_feature_cache (
    cache_key TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

-- Cumulative fingerprints are refreshed during offline imports. The dashboard
-- can resolve cutoff-safe bundle versions with one indexed lookup instead of
-- scanning historical laps during a prediction request.
CREATE TABLE IF NOT EXISTS event_data_versions (
    event_date TEXT PRIMARY KEY,
    cumulative_version TEXT NOT NULL
);

-- Durable provider and synchronization history. These records are appendable
-- operational metadata. Creating them never rewrites existing race data.
CREATE TABLE IF NOT EXISTS ingestion_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,
    data_type TEXT NOT NULL,
    season INTEGER,
    event_id TEXT,
    started_at_utc TEXT NOT NULL,
    finished_at_utc TEXT,
    source_timestamp_utc TEXT,
    records_retrieved INTEGER NOT NULL DEFAULT 0,
    records_inserted INTEGER NOT NULL DEFAULT 0,
    records_updated INTEGER NOT NULL DEFAULT 0,
    records_failed INTEGER NOT NULL DEFAULT 0,
    retry_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    error_summary TEXT
);

CREATE TABLE IF NOT EXISTS sync_jobs (
    job_key TEXT PRIMARY KEY,
    job_type TEXT NOT NULL,
    status TEXT NOT NULL,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    created_at_utc TEXT NOT NULL,
    started_at_utc TEXT NOT NULL,
    finished_at_utc TEXT,
    error_summary TEXT,
    result_json TEXT
);

-- Canonical provider-backed records. Source payloads are intentionally
-- normalized to the fields actually supplied; missing provider fields stay NULL.
CREATE TABLE IF NOT EXISTS drivers (
    driver_id TEXT PRIMARY KEY, code TEXT, number TEXT, given_name TEXT NOT NULL,
    family_name TEXT NOT NULL, date_of_birth TEXT, nationality TEXT, source TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS constructors (
    constructor_id TEXT PRIMARY KEY, name TEXT NOT NULL, nationality TEXT, source TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS season_driver_roster (
    season INTEGER NOT NULL, driver_id TEXT NOT NULL REFERENCES drivers(driver_id),
    constructor_id TEXT REFERENCES constructors(constructor_id), source TEXT NOT NULL,
    PRIMARY KEY(season, driver_id, constructor_id)
);
CREATE TABLE IF NOT EXISTS race_results (
    event_id TEXT NOT NULL REFERENCES events(event_id), driver_id TEXT NOT NULL,
    constructor_id TEXT, grid INTEGER, position INTEGER, position_text TEXT, points REAL,
    laps INTEGER, status TEXT, time_text TEXT, time_millis INTEGER, fastest_lap INTEGER,
    fastest_lap_rank INTEGER, fastest_lap_time TEXT, source TEXT NOT NULL,
    PRIMARY KEY(event_id, driver_id)
);
CREATE TABLE IF NOT EXISTS qualifying_results (
    event_id TEXT NOT NULL REFERENCES events(event_id), driver_id TEXT NOT NULL,
    constructor_id TEXT, position INTEGER, q1 TEXT, q2 TEXT, q3 TEXT, source TEXT NOT NULL,
    PRIMARY KEY(event_id, driver_id)
);
CREATE TABLE IF NOT EXISTS lap_observations (
    event_id TEXT NOT NULL REFERENCES events(event_id), driver_id TEXT NOT NULL,
    lap_number INTEGER NOT NULL, position INTEGER, lap_time TEXT, source TEXT NOT NULL,
    PRIMARY KEY(event_id, driver_id, lap_number)
);
CREATE TABLE IF NOT EXISTS pit_stops (
    event_id TEXT NOT NULL REFERENCES events(event_id), driver_id TEXT NOT NULL,
    stop_number INTEGER NOT NULL, lap INTEGER, time_text TEXT, duration_seconds REAL,
    source TEXT NOT NULL, PRIMARY KEY(event_id, driver_id, stop_number)
);
CREATE TABLE IF NOT EXISTS model_registry (
    model_id TEXT PRIMARY KEY, model_name TEXT NOT NULL, version TEXT NOT NULL,
    created_at_utc TEXT NOT NULL, training_window TEXT, data_fingerprint TEXT,
    feature_schema_json TEXT, python_version TEXT, sklearn_version TEXT,
    metrics_json TEXT, artifact_path TEXT, artifact_sha256 TEXT,
    approval_status TEXT NOT NULL DEFAULT 'CANDIDATE', promoted_at_utc TEXT,
    rollback_to_model_id TEXT, UNIQUE(model_name, version)
);
CREATE TABLE IF NOT EXISTS predictions (
    prediction_id TEXT PRIMARY KEY, event_id TEXT NOT NULL, season INTEGER NOT NULL,
    driver_code TEXT NOT NULL, team TEXT, predicted_at_utc TEXT NOT NULL,
    information_cutoff_utc TEXT, predicted_tyres_json TEXT, pit_windows_json TEXT,
    stop_count INTEGER, simulated_race_time REAL, model_id TEXT, support_json TEXT,
    weather_assumptions_json TEXT, actual_outcome_available INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS prediction_comparisons (
    prediction_id TEXT PRIMARY KEY REFERENCES predictions(prediction_id),
    compared_at_utc TEXT NOT NULL, actual_stop_count INTEGER,
    stop_count_error REAL, actual_tyres_json TEXT, tyre_sequence_match INTEGER,
    actual_pit_laps_json TEXT, pit_window_deviation_json TEXT, sample_size INTEGER NOT NULL DEFAULT 0
);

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

CREATE INDEX IF NOT EXISTS idx_events_season ON events(season, event_date, round);
CREATE INDEX IF NOT EXISTS idx_events_circuit ON events(circuit, season);
CREATE INDEX IF NOT EXISTS idx_laps_event_driver ON laps(event_id, Driver, LapNumber);
CREATE INDEX IF NOT EXISTS idx_laps_date_circuit ON laps(EventDate, Circuit);
CREATE INDEX IF NOT EXISTS idx_laps_compound_age ON laps(Compound, TyreLife);
CREATE INDEX IF NOT EXISTS idx_pit_transition_event ON pit_transitions(season, race, driver);
CREATE INDEX IF NOT EXISTS idx_weather_event_date ON weather_observations(event_id, observed_at);
CREATE INDEX IF NOT EXISTS idx_laps_cutoff_context ON laps(EventDate, Season, Circuit, Driver, Compound);
CREATE INDEX IF NOT EXISTS idx_laps_circuit_compound_age ON laps(Circuit, Compound, TyreLife, EventDate);
CREATE INDEX IF NOT EXISTS idx_event_data_versions_date ON event_data_versions(event_date);
CREATE INDEX IF NOT EXISTS idx_pit_season_round_race ON pit_transitions(season, round, race);
CREATE INDEX IF NOT EXISTS idx_pit_circuit_season ON pit_transitions(circuit, season, pit_lap);
CREATE INDEX IF NOT EXISTS idx_circuit_history_event_driver ON circuit_history_laps(event_id, driver, lap_number);
CREATE INDEX IF NOT EXISTS idx_circuit_history_date_circuit ON circuit_history_laps(event_date, circuit);
CREATE INDEX IF NOT EXISTS idx_circuit_history_pits_event ON circuit_history_pit_stops(event_id, driver, pit_lap);
CREATE INDEX IF NOT EXISTS idx_ingestion_provider_time ON ingestion_runs(provider, started_at_utc);
CREATE INDEX IF NOT EXISTS idx_ingestion_event_type ON ingestion_runs(event_id, data_type);
CREATE INDEX IF NOT EXISTS idx_sync_jobs_status ON sync_jobs(status, started_at_utc);
CREATE INDEX IF NOT EXISTS idx_race_results_event ON race_results(event_id, position);
CREATE INDEX IF NOT EXISTS idx_qualifying_event ON qualifying_results(event_id, position);
CREATE INDEX IF NOT EXISTS idx_lap_observations_event_driver ON lap_observations(event_id, driver_id, lap_number);
CREATE INDEX IF NOT EXISTS idx_predictions_event_driver ON predictions(event_id, driver_code, predicted_at_utc);
CREATE INDEX IF NOT EXISTS idx_prediction_comparisons_date ON prediction_comparisons(compared_at_utc);
CREATE INDEX IF NOT EXISTS idx_driver_alias_lookup ON driver_aliases(alias);
CREATE INDEX IF NOT EXISTS idx_driver_standings_season_round ON driver_standings(season, round, position);
CREATE INDEX IF NOT EXISTS idx_constructor_standings_season_round ON constructor_standings(season, round, position);
CREATE INDEX IF NOT EXISTS idx_circuit_layouts_circuit_season ON circuit_layouts(circuit_key, season, round);
