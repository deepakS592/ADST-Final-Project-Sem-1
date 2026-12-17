from __future__ import annotations

from services import database
from services.historical_ingestion import backfill_historical, historical_coverage, import_historical_event
from services.analytics.prediction_accuracy import evaluate_event_predictions, prediction_accuracy_summary, store_prediction
from services.model_registry import model_history, promote_model, register_artifact, rollback_model
from services.database import _PostgresConnection
from jolpica_f1 import JolpicaF1Client
from services.live_monitor import live_status


class FakeJolpica:
    retry_count = 0

    def fetch_schedule(self, season=None):
        return [{"season": str(season), "round": "1", "raceName": "Test Grand Prix", "date": "2025-03-02",
                 "Circuit": {"circuitName": "Test Circuit", "Location": {"country": "Testland", "locality": "Test"}}}]

    def fetch_results(self, season, round_number):
        return self.fetch_schedule(season)[0], [{
            "position": "1", "positionText": "1", "points": "25", "grid": "1", "laps": "57", "status": "Finished",
            "Driver": {"driverId": "driver_one", "code": "ONE", "permanentNumber": "1", "givenName": "One", "familyName": "Driver", "nationality": "Test", "dateOfBirth": "2000-01-01"},
            "Constructor": [{"constructorId": "team_one", "name": "Team One", "nationality": "Test"}],
            "Time": {"millis": "5000000", "time": "+0.000"},
            "FastestLap": {"lap": "35", "rank": "1", "Time": {"time": "1:20.000"}},
        }]

    def fetch_qualifying(self, season, round_number):
        return self.fetch_schedule(season)[0], [{
            "position": "1", "Q1": "1:20.000", "Q2": "1:19.000", "Q3": "1:18.000",
            "Driver": {"driverId": "driver_one", "code": "ONE", "givenName": "One", "familyName": "Driver"},
            "Constructor": [{"constructorId": "team_one", "name": "Team One"}],
        }]

    def fetch_driver_standings(self, season, round_number):
        return [{"position": "1", "points": "25", "wins": "1",
                 "Driver": {"driverId": "driver_one", "code": "ONE", "givenName": "One", "familyName": "Driver"}}]

    def fetch_constructor_standings(self, season, round_number):
        return [{"position": "1", "points": "25", "wins": "1",
                 "Constructor": {"constructorId": "team_one", "name": "Team One"}}]

    def fetch_laps(self, season, round_number):
        return self.fetch_schedule(season)[0], [{"driver": "driver_one", "lap_number": lap, "lap_time": 80.1, "position": 1} for lap in range(1, 4)]

    def fetch_pit_stops(self, season, round_number):
        return [{"driver": "driver_one", "pit_lap": 20, "stop_number": 1, "duration_seconds": 2.4}]


def test_event_ingestion_stores_normalized_data_and_actual_participants(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "historical.sqlite")
    result = import_historical_event(2025, 1, client=FakeJolpica())
    assert result["status"] == "SUCCEEDED"
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM race_results").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM qualifying_results").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM lap_observations").fetchone()[0] == 3
        assert connection.execute("SELECT COUNT(*) FROM pit_stops").fetchone()[0] == 1
        assert connection.execute("SELECT driver_code FROM event_drivers").fetchone()[0] == "ONE"
        assert connection.execute("SELECT COUNT(*) FROM season_driver_roster WHERE season=2025").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM driver_standings WHERE season=2025").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM constructor_standings WHERE season=2025").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM driver_aliases WHERE driver_id='driver_one'").fetchone()[0] >= 3


def test_event_ingestion_is_idempotent_and_coverage_is_field_specific(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "historical.sqlite")
    api = FakeJolpica()
    first = import_historical_event(2025, 1, client=api)
    second = import_historical_event(2025, 1, client=api)
    assert first["event_id"] == second["event_id"]
    coverage = historical_coverage()
    assert coverage[0]["results_events"] == 1
    assert coverage[0]["qualifying_events"] == 1
    assert coverage[0]["driver_standings_events"] == 1
    assert coverage[0]["constructor_standings_events"] == 1
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM race_results").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM lap_observations").fetchone()[0] == 3


def test_backfill_dry_run_and_event_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "historical.sqlite")
    plan = backfill_historical(season=2025, dry_run=True, client=FakeJolpica())
    assert plan["planned_events"] == 1
    assert backfill_historical(season=2025, limit=0, client=FakeJolpica())["processed_events"] == 0


def test_schema_migrations_are_additive_and_preserve_records(tmp_path, monkeypatch):
    path = tmp_path / "legacy.sqlite"
    monkeypatch.setattr(database, "DATABASE_PATH", path)
    with database.connect() as connection:
        connection.execute("CREATE TABLE legacy_note(value TEXT)")
        connection.execute("INSERT INTO legacy_note VALUES('keep')")
    database.initialize_schema()
    with database.connect() as connection:
        assert connection.execute("SELECT value FROM legacy_note").fetchone()[0] == "keep"
        versions = [row[0] for row in connection.execute("SELECT version FROM schema_migrations ORDER BY version")]
        assert versions == [1, 2, 3, 4, 5]
        assert connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='event_aliases'").fetchone()
        assert connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='race_results'").fetchone()


def test_prediction_accuracy_is_persisted_and_only_evaluated_with_observed_race_laps(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "accuracy.sqlite")
    database.initialize_schema()
    with database.connect() as connection:
        connection.execute("INSERT INTO events(event_id,season,round,race,circuit,event_date,season_status) VALUES('accuracy-event',2025,1,'Accuracy GP','Test Circuit','2025-03-02','historical')")
    payload = {"event": {"event_id": "accuracy-event", "season": 2025}, "driver": {"driver_code": "ONE"}, "model_id": "rf:test-v1",
               "result": {"expected_strategy": {"strategy": "SOFT → HARD", "pit_laps": [2], "stops": 1}, "training_cutoff_time_utc": "2025-03-02T00:00:00Z"},
               "weather_context": {"forecast_available": False, "dry_baseline_assumption_applied": True}}
    prediction_id = store_prediction(payload)
    assert prediction_id
    assert evaluate_event_predictions("accuracy-event")["evaluated"] == 0
    with database.connect() as connection:
        for lap, stint, compound in ((1, 1, "SOFT"), (2, 1, "SOFT"), (3, 2, "HARD")):
            connection.execute(
                "INSERT INTO laps(event_id,Season,Round,Race,Driver,Compound,LapNumber,Stint) VALUES(?,?,?,?,?,?,?,?)",
                ("accuracy-event", 2025, 1, "Accuracy GP", "ONE", compound, lap, stint),
            )
    assert evaluate_event_predictions("accuracy-event")["evaluated"] == 1
    summary = prediction_accuracy_summary()
    assert summary["sample_size"] == 1
    assert summary["total_predictions"] == 1
    assert summary["evaluated_completed_races"] == 1
    assert summary["pending_predictions"] == 0
    assert summary["mean_absolute_stop_count_error"] == 0
    assert summary["stop_count_exact_accuracy"] == 1
    assert summary["tyre_sequence_accuracy"] == 1
    assert summary["by_circuit"][0]["circuit"] == "Test Circuit"
    assert summary["by_model"][0]["model_id"] == "rf:test-v1"
    assert summary["lap_time_prediction_error"]["available"] is False


def test_model_registry_requires_measured_non_regression_and_supports_rollback(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "models.sqlite")
    first_file, second_file, third_file = (tmp_path / name for name in ("rf-v1.pkl", "rf-v2.pkl", "rf-v3.pkl"))
    first_file.write_bytes(b"existing-random-forest")
    second_file.write_bytes(b"challenger-random-forest")
    third_file.write_bytes(b"worse-random-forest")
    champion = register_artifact(model_name="lap_time", version="existing", artifact_path=first_file,
                                 metrics={"mae": 1.0, "evaluation_status": "TEMPORAL_VALIDATED", "evaluation_samples": 40}, feature_schema=["lap-time-v1"])
    assert promote_model(champion["model_id"], metric="mae")["status"] == "CHAMPION"
    candidate = register_artifact(model_name="lap_time", version="challenger", artifact_path=second_file,
                                  metrics={"mae": 0.8, "evaluation_status": "TEMPORAL_VALIDATED", "evaluation_samples": 40}, feature_schema=["lap-time-v1"])
    assert promote_model(candidate["model_id"], metric="mae")["status"] == "CHAMPION"
    assert rollback_model(champion["model_id"])["status"] == "CHAMPION"
    worse = register_artifact(model_name="lap_time", version="worse", artifact_path=third_file,
                              metrics={"mae": 1.2, "evaluation_status": "TEMPORAL_VALIDATED", "evaluation_samples": 40}, feature_schema=["lap-time-v1"])
    import pytest
    with pytest.raises(ValueError, match="improvement threshold"):
        promote_model(worse["model_id"], metric="mae")
    assert len(model_history(model_name="lap_time")) == 3


def test_postgresql_sql_compatibility_rewrites_existing_sql_safely():
    assert _PostgresConnection._sql("SELECT * FROM events WHERE season=?") == "SELECT * FROM events WHERE season=%s"
    assert _PostgresConnection._sql("SELECT Driver, LapNumber FROM laps WHERE Season=?") == 'SELECT "Driver", "LapNumber" FROM laps WHERE "Season"=%s'
    assert _PostgresConnection._sql("INSERT OR IGNORE INTO events(event_id) VALUES (?)") == "INSERT INTO events(event_id) VALUES (%s) ON CONFLICT DO NOTHING"
    replacement = _PostgresConnection._sql("INSERT OR REPLACE INTO app_metadata(key,value) VALUES (?,?)")
    assert replacement.endswith("ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value")


def test_jolpica_event_result_pagination_collects_all_participants():
    client = JolpicaF1Client(cache=False)
    calls = []
    def page(_route, params):
        offset = params["offset"]
        calls.append(offset)
        index = offset + 1
        return {"total": 2, "limit": 1, "RaceTable": {"Races": [{"season": "2025", "round": "1", "Results": [
            {"Driver": {"driverId": f"driver_{index}"}, "position": str(index)}
        ]}]}}
    client._get_json = page
    metadata, rows = client.fetch_results(2025, 1)
    assert metadata["round"] == "1"
    assert [row["Driver"]["driverId"] for row in rows] == ["driver_1", "driver_2"]
    assert calls == [0, 1]


def test_future_events_are_never_included_in_accuracy_evaluation(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "future.sqlite")
    database.initialize_schema()
    with database.connect() as connection:
        connection.execute("INSERT INTO events(event_id,season,round,race,event_date,season_status) VALUES('future-event',2050,1,'Future GP','2050-03-02','upcoming')")
        connection.execute("INSERT INTO laps(event_id,Season,Round,Race,Driver,Compound,LapNumber,Stint) VALUES('future-event',2050,1,'Future GP','ONE','SOFT',1,1)")
    store_prediction({"event": {"event_id": "future-event", "season": 2050}, "driver": {"driver_code": "ONE"},
                      "result": {"expected_strategy": {"strategy": "SOFT", "pit_laps": []}}})
    assert evaluate_event_predictions("future-event")["evaluated"] == 0


def test_live_monitor_reports_unavailable_without_reusing_historical_values(monkeypatch):
    monkeypatch.delenv("F1_LIVE_TIMING_RECORDER", raising=False)
    state = live_status()
    assert state["status"] == "LIVE DATA UNAVAILABLE"
    assert state["active_session"] is None
    assert state["freshness"] is None
    assert state["snapshot_persistence"] is False
    assert "not shown as live" in state["message"]


def test_sqlite_transaction_rollback_keeps_previous_state(tmp_path, monkeypatch):
    import pytest
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "rollback.sqlite")
    database.initialize_schema()
    with pytest.raises(RuntimeError, match="rollback test"):
        with database.connect() as connection:
            connection.execute("INSERT INTO events(event_id,season,round,race,event_date) VALUES('rolled-back',2040,1,'Rollback GP','2040-01-01')")
            raise RuntimeError("rollback test")
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM events WHERE event_id='rolled-back'").fetchone()[0] == 0
