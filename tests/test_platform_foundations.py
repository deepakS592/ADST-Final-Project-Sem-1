from __future__ import annotations

import io
import json

import pytest

from services import database
from services.analytics.data_coverage import season_coverage
from services.ingestion.ledger import (
    claim_sync_job,
    finish_ingestion,
    finish_sync_job,
    ingestion_history,
    start_ingestion,
)


@pytest.fixture
def platform_database(tmp_path, monkeypatch):
    path = tmp_path / "platform.sqlite"
    monkeypatch.setattr(database, "DATABASE_PATH", path)
    database.initialize_schema()
    return path


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


def test_ingestion_ledger_records_success_and_error_without_stack_trace(platform_database):
    run_id = start_ingestion("test-provider", "lap_times", season=2025, retry_count=1)
    finish_ingestion(run_id, status="PARTIAL", records_retrieved=8, records_inserted=6, records_failed=2, error="two records unavailable")
    row = ingestion_history(limit=1)[0]
    assert row["id"] == run_id
    assert row["provider"] == "test-provider"
    assert row["season"] == 2025
    assert row["status"] == "PARTIAL"
    assert (row["records_retrieved"], row["records_inserted"], row["records_failed"]) == (8, 6, 2)
    assert row["error_summary"] == "two records unavailable"
    assert row["finished_at_utc"]


def test_sync_job_claim_is_idempotent_and_failed_jobs_can_retry(platform_database):
    assert claim_sync_job("daily:test", "sync_all") is True
    assert claim_sync_job("daily:test", "sync_all") is False


def test_versioned_migrations_are_recorded_and_preserve_existing_rows(platform_database):
    with database.connect() as connection:
        connection.execute("INSERT INTO events(event_id,season,round,race,circuit,event_date) VALUES(?,?,?,?,?,?)",
                           ("preserve-migration", 2020, 1, "Existing", "Circuit", "2020-01-01"))
        versions = [row[0] for row in connection.execute("SELECT version FROM schema_migrations ORDER BY version")]
        assert versions == [1, 2, 3, 4, 5]
        assert connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='event_aliases'").fetchone()
        assert connection.execute("SELECT race FROM events WHERE event_id='preserve-migration'").fetchone()[0] == "Existing"
        indexes = [row[1] for row in connection.execute("PRAGMA index_list('driver_aliases')")]
        assert "idx_driver_alias_lookup" in indexes
    finish_sync_job("daily:test", status="FAILED", error="temporary source failure")
    assert claim_sync_job("daily:test", "sync_all") is True
    finish_sync_job("daily:test", status="SUCCEEDED", result={"events": 2})
    assert claim_sync_job("daily:test", "sync_all") is False


def test_data_coverage_reports_observed_and_missing_races(platform_database):
    with database.connect() as connection:
        for round_number in range(1, 4):
            event_id = f"coverage-check-{round_number}"
            connection.execute(
                "INSERT INTO events(event_id,season,round,race,circuit,event_date,season_status) VALUES (?,?,?,?,?,?,?)",
                (event_id, 2030, round_number, f"Coverage {round_number}", "Test Circuit", "2029-12-01", "historical"),
            )
            if round_number == 1:
                connection.execute(
                    "INSERT INTO laps(event_id,Season,Round,Race,EventDate,Driver,Compound,LapNumber,LapTime) VALUES (?,?,?,?,?,?,?,?,?)",
                    (event_id, 2030, round_number, "Coverage 1", "2029-12-01", "TST", "SOFT", 1, 90.0),
                )
    matrix = season_coverage(2030, on_date=__import__("datetime").date(2030, 1, 1))
    assert matrix["scheduled_races"] == 3
    assert matrix["races_with_observed_laps"] == 1
    assert matrix["races_missing_lap_observations"] == 2
    assert matrix["events"][0]["overall_status"] == "partial"
    assert matrix["events"][1]["race_laps"]["status"] == "unavailable"
    assert matrix["events"][1]["race_results"]["note"].startswith("Race-result records")


def test_coverage_endpoint_validates_and_returns_per_event_matrix(platform_database):
    import app as app_module

    with database.connect() as connection:
        for round_number in range(1, 26):
            event_id = f"api-coverage-{round_number}"
            event_day = f"2026-{(round_number - 1) // 28 + 1:02d}-{(round_number - 1) % 28 + 1:02d}"
            connection.execute(
                "INSERT INTO events(event_id,season,round,race,circuit,event_date,season_status) VALUES (?,?,?,?,?,?,?)",
                (event_id, 2026, round_number, f"API Round {round_number}", "Coverage Circuit", event_day, "historical"),
            )
            if round_number == 1:
                connection.execute(
                    "INSERT INTO laps(event_id,Season,Round,Race,EventDate,Driver,Compound,LapNumber,LapTime) VALUES (?,?,?,?,?,?,?,?,?)",
                    (event_id, 2026, round_number, "API Round 1", event_day, "TST", "SOFT", 1, 90.0),
                )
    client = app_module.create_app(initialize_data=False).test_client()
    assert client.get("/api/data-coverage?season=nope").status_code == 400
    response = client.get("/api/data-coverage?season=2026")
    assert response.status_code == 200
    assert response.json["scheduled_races"] >= 25
    assert len(response.json["events"]) == response.json["scheduled_races"]
    observed_event = next(row for row in response.json["events"] if row["event_id"] == "api-coverage-1")
    assert observed_event["race_laps"]["records"] == 1
    assert client.get("/api/ingestion/status?limit=invalid").status_code == 400
    ingestion = client.get("/api/ingestion/status").json
    assert set(ingestion) == {"runs", "jobs"}
    providers = client.get("/api/providers/status").json
    assert "last recorded ingestion outcome" in providers["basis"]


def test_model_registry_artifact_integrity_and_schema_validation(platform_database, tmp_path):
    from services.model_registry import find_registered_artifact, register_artifact
    artifact = tmp_path / "cutoff-bundle.joblib"
    artifact.write_bytes(b"stable cutoff model bytes")
    schema = ["bundle_version", "event_id", "cutoff_utc", "data_version", "fingerprint"]
    registered = register_artifact(model_name="test-cutoff", version="20260101:abc", artifact_path=artifact,
                                   feature_schema=schema, data_fingerprint="abc", approval_status="CUTOFF_VALIDATED")
    validated = find_registered_artifact(artifact, data_fingerprint="abc", feature_schema=schema)
    assert validated["model_id"] == registered["model_id"]
    with pytest.raises(ValueError, match="does not match"):
        find_registered_artifact(artifact, data_fingerprint="different", feature_schema=schema)
    artifact.write_bytes(b"modified artifact")
    with pytest.raises(ValueError, match="checksum"):
        find_registered_artifact(artifact, data_fingerprint="abc", feature_schema=schema)


def test_model_champion_promotion_requires_temporal_evaluation(platform_database, tmp_path):
    from services.model_registry import promote_model, register_artifact
    artifact = tmp_path / "candidate.joblib"
    artifact.write_bytes(b"candidate bytes")
    candidate = register_artifact(model_name="protected-model", version="candidate", artifact_path=artifact,
                                  metrics={"mae": 0.1}, feature_schema=["lap:LapNumber"])
    with pytest.raises(ValueError, match="temporal evaluation"):
        promote_model(candidate["model_id"], metric="mae")


def test_live_status_does_not_relabel_historical_values_as_live(monkeypatch):
    from services.live_monitor import live_status
    monkeypatch.delenv("F1_LIVE_TIMING_RECORDER", raising=False)
    status = live_status()
    assert status["status"] == "LIVE DATA UNAVAILABLE"
    assert status["active_session"] is None
    assert "Historical session data is not shown as live timing" in status["message"]


def test_live_monitor_exposes_only_fresh_normalized_recorder_snapshots(monkeypatch, tmp_path):
    from datetime import datetime, timezone
    from services.live_monitor import live_status
    snapshot_path = tmp_path / "live.json"
    snapshot_path.write_text(json.dumps({"timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "session": "Race", "session_status": "RUNNING", "drivers": [{"position": 1, "code": "AAA"}],
        "weather": {"air_temperature": 24}, "race_control": ["GREEN"]}), encoding="utf-8")
    monkeypatch.setenv("F1_LIVE_TIMING_SNAPSHOT", str(snapshot_path))
    fresh = live_status()
    assert fresh["status"] == "LIVE DATA AVAILABLE"
    assert fresh["drivers"][0]["code"] == "AAA"
    snapshot_path.write_text(json.dumps({"timestamp_utc": "2020-01-01T00:00:00Z", "session": "Race",
        "drivers": [{"position": 1}]}), encoding="utf-8")
    stale = live_status()
    assert stale["status"] == "LIVE DATA STALE"
    assert stale["drivers"] == []


def test_data_center_api_reports_storage_sync_model_and_live_state(platform_database):
    import app as app_module
    run_id = start_ingestion("provider", "calendar")
    finish_ingestion(run_id, status="SUCCEEDED")
    with database.connect() as connection:
        connection.execute("INSERT INTO sync_jobs(job_key,job_type,status,attempt_count,created_at_utc,started_at_utc,finished_at_utc) VALUES(?,?,?,?,?,?,?)",
                           ("data-center", "test", "SUCCEEDED", 1, "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z"))
    client = app_module.create_app(initialize_data=False).test_client()
    response = client.get("/api/data-center?season=2026")
    assert response.status_code == 200
    assert response.json["database"] == "SQLite"
    assert response.json["last_successful_sync"] == "2026-01-01T00:01:00Z"
    assert response.json["live_data"]["status"] == "LIVE DATA UNAVAILABLE"


def test_independent_worker_dispatches_cutoff_bundle_job_outside_flask(monkeypatch, platform_database, capsys):
    from types import SimpleNamespace
    import scripts.worker as worker
    calls = []
    monkeypatch.setattr("sys.argv", ["worker", "train"])
    monkeypatch.setattr(worker.subprocess, "run", lambda command, **kwargs: (calls.append(command) or SimpleNamespace(returncode=0, stdout="ready", stderr="")))
    assert worker.main() == 0
    assert calls[0][1:] == ["scripts/train_model.py", "--asof-upcoming"]
    assert '"status": "SUCCEEDED"' in capsys.readouterr().out


def test_jolpica_persistent_cache_avoids_repeated_http_requests(tmp_path, monkeypatch):
    import jolpica_f1

    calls = []
    body = json.dumps({"MRData": {"total": "0", "limit": "100", "RaceTable": {"Races": []}}}).encode()
    monkeypatch.setattr(jolpica_f1, "urlopen", lambda *_args, **_kwargs: (calls.append(1) or _Response(body)))
    monkeypatch.setattr(jolpica_f1.time, "sleep", lambda *_args: None)
    client = jolpica_f1.JolpicaF1Client(cache_path=tmp_path / "api-cache.sqlite", cache_ttl_seconds=600)
    first = client._get_json("2025/races.json")
    second = client._get_json("2025/races.json")
    assert first == second
    assert len(calls) == 1
    assert client.requests_made == 1


def test_jolpica_retries_throttling_and_counts_retries(tmp_path, monkeypatch):
    import jolpica_f1

    attempts = []
    body = json.dumps({"MRData": {"total": "0", "limit": "100", "RaceTable": {"Races": []}}}).encode()

    def fake_urlopen(*_args, **_kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise jolpica_f1.HTTPError("https://api.jolpi.ca/test", 429, "throttled", None, None)
        return _Response(body)

    monkeypatch.setattr(jolpica_f1, "urlopen", fake_urlopen)
    monkeypatch.setattr(jolpica_f1.time, "sleep", lambda *_args: None)
    client = jolpica_f1.JolpicaF1Client(cache_path=tmp_path / "no-cache.sqlite", cache=False)
    assert client._get_json("2025/races.json")["RaceTable"]["Races"] == []
    assert len(attempts) == 2
    assert client.retry_count == 1


def test_jolpica_rejects_incomplete_pagination(tmp_path):
    import jolpica_f1

    client = jolpica_f1.JolpicaF1Client(cache_path=tmp_path / "no-cache.sqlite", cache=False)
    pages = iter([
        {"total": "201", "limit": "100", "RaceTable": {"Races": [{"round": "1"}]}},
        {"total": "201", "limit": "100", "RaceTable": {"Races": []}},
    ])
    client._get_json = lambda *_args, **_kwargs: next(pages)
    with pytest.raises(jolpica_f1.JolpicaError, match="pagination ended early"):
        client._race_pages("2025/races.json")


def test_calendar_ingestion_writes_ledger_and_empty_refresh_is_partial(platform_database, tmp_path, monkeypatch):
    import calendar_import

    monkeypatch.setattr(calendar_import, "CALENDAR_UPDATES_PATH", tmp_path / "calendar.csv")

    class EmptySource:
        def fetch_schedule(self, year):
            return []

    result = calendar_import.update_calendar([2032], client=EmptySource())
    assert result["refreshed_seasons"] == []
    row = ingestion_history(limit=1)[0]
    assert row["data_type"] == "calendar"
    assert row["status"] == "PARTIAL"
    assert row["id"] == result["ingestion_run_id"]
