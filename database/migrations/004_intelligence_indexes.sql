CREATE INDEX IF NOT EXISTS idx_driver_alias_lookup ON driver_aliases(alias);
CREATE INDEX IF NOT EXISTS idx_driver_standings_season_round ON driver_standings(season, round, position);
CREATE INDEX IF NOT EXISTS idx_constructor_standings_season_round ON constructor_standings(season, round, position);
CREATE INDEX IF NOT EXISTS idx_circuit_layouts_circuit_season ON circuit_layouts(circuit_key, season, round);
