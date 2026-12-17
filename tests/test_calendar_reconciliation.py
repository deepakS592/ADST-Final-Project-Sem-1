from __future__ import annotations

import json
from types import SimpleNamespace

import pandas as pd
import pytest

from services import data_service, database


@pytest.fixture
def local_database(tmp_path, monkeypatch):
    path = tmp_path / "calendar-reconciliation.sqlite"
    monkeypatch.setattr(database, "DATABASE_PATH", path)
    database.initialize_schema()
    return path


def _calendar_file(path, rows):
    pd.DataFrame(rows, columns=[
        "Season", "Round", "Race", "OfficialEventName", "Circuit", "Country", "Location",
        "EventDate", "RaceLaps", "RaceLapsSource", "RaceLapsSampleSize", "RaceLapsConfidence",
        "RaceLapsUncertainty", "SourceURL", "CalendarSource",
    ]).to_csv(path, index=False)


def test_calendar_refresh_preserves_canonical_event_and_dependents(tmp_path, monkeypatch, local_database):
    calendar_path = tmp_path / "calendar.csv"
    monkeypatch.setattr(data_service, "CALENDAR_UPDATES_PATH", calendar_path)
    _calendar_file(calendar_path, [{
        "Season": 2026, "Round": 21, "Race": "New Grand Prix Name",
        "OfficialEventName": "New Official Grand Prix", "Circuit": "Updated Circuit Label",
        "Country": "Exampleland", "Location": "New City", "EventDate": "2026-12-06",
        "RaceLaps": None, "RaceLapsSource": None, "RaceLapsSampleSize": None,
        "RaceLapsConfidence": None, "RaceLapsUncertainty": None,
        "SourceURL": "https://example.test/2026", "CalendarSource": "Jolpica F1 race calendar",
    }])
    event_id = "2026-21-canonical-existing"
    with database.connect() as conn:
        conn.execute(
            "INSERT INTO events(event_id,season,round,race,event_name,official_event_name,circuit,country,location,event_date,"
            "race_laps,race_laps_source,race_laps_sample_size,race_laps_confidence,race_laps_uncertainty,season_status) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (event_id, 2026, 21, "Old Grand Prix", "Old Grand Prix", "Old Official Name", "Old Circuit",
             "Oldland", "Old City", "2026-11-29", 58, "Official FIA event timetable", 0, "HIGH", '{"official":true}', "upcoming"),
        )
        conn.execute(
            "INSERT INTO circuit_layouts(layout_id,event_id,circuit_key,season,round,geometry_json,turns_json,svg_content,source,license_note,created_at_utc) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("layout-2026-21", event_id, "old-circuit", 2026, 21, "{}", "[]", "<svg/>", "test", "test", "2026-01-01T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO event_aliases(event_id,provider,provider_event_id,alias,event_type,source) VALUES(?,?,?,?,?,?)",
            (event_id, "legacy-provider", "round-21", "Old Grand Prix", "GRAND_PRIX", "historic feed"),
        )
        archive_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='event_merge_archive'"
        ).fetchone()
        if archive_exists:
            conn.execute(
                "INSERT INTO event_merge_archive(table_name,old_event_id,canonical_event_id,row_json) VALUES(?,?,?,?)",
                ("events", "retired-alias-id", event_id, "{}"),
            )

    assert data_service.sync_calendar_metadata(refreshed_seasons=[2026]) == 0
    with database.connect() as conn:
        event = conn.execute("SELECT * FROM events WHERE season=? AND round=?", (2026, 21)).fetchone()
        assert event["event_id"] == event_id
        assert event["race"] == "New Grand Prix Name"
        assert event["official_event_name"] == "New Official Grand Prix"
        assert event["event_date"] == "2026-12-06"
        assert event["circuit"] == "Updated Circuit Label"
        assert event["race_laps"] == 58
        assert event["race_laps_source"] == "Official FIA event timetable"
        layout = conn.execute("SELECT * FROM circuit_layouts WHERE layout_id='layout-2026-21'").fetchone()
        assert layout["event_id"] == event_id
        assert layout["geometry_json"] == "{}"
        aliases = {row[0] for row in conn.execute("SELECT alias FROM event_aliases WHERE event_id=?", (event_id,))}
        assert {"Old Grand Prix", "New Grand Prix Name", "New Official Grand Prix"} <= aliases
        assert conn.execute("SELECT COUNT(*) FROM events WHERE season=2026 AND round=21").fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM (SELECT season,round FROM events GROUP BY season,round HAVING COUNT(*)>1)"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM event_aliases a LEFT JOIN events e ON e.event_id=a.event_id WHERE e.event_id IS NULL"
        ).fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        if archive_exists:
            assert conn.execute("SELECT canonical_event_id FROM event_merge_archive").fetchone()[0] == event_id


def test_calendar_refresh_adds_new_round_and_never_removes_absent_event(tmp_path, monkeypatch, local_database):
    calendar_path = tmp_path / "calendar.csv"
    monkeypatch.setattr(data_service, "CALENDAR_UPDATES_PATH", calendar_path)
    with database.connect() as conn:
        conn.execute("INSERT INTO events(event_id,season,round,race,season_status) VALUES(?,?,?,?,?)",
                     ("2035-round-9", 2035, 9, "Known Round", "upcoming"))
    _calendar_file(calendar_path, [{
        "Season": 2035, "Round": 10, "Race": "New Round", "OfficialEventName": "New Round Official",
        "Circuit": "New Circuit", "Country": "Newland", "Location": "New City", "EventDate": "2035-10-10",
        "RaceLaps": None, "CalendarSource": "Jolpica F1 race calendar",
    }])
    assert data_service.sync_calendar_metadata(refreshed_seasons=[2035]) == 1
    assert data_service.sync_calendar_metadata(refreshed_seasons=[2035]) == 0
    with database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM events WHERE season=2035 AND round=9").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM events WHERE season=2035 AND round=10").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM events WHERE season=2035 AND round=10").fetchone()[0] == 1


def test_worker_sync_status_comes_from_inner_summary(monkeypatch, local_database, capsys):
    import scripts.worker as worker

    cases = [
        ({"status": "SUCCEEDED", "result": {"sync_status": "complete"}}, 0, "SUCCEEDED"),
        ({"status": "PARTIAL", "result": {"sync_status": "partial", "unavailable": ["race"]}}, 0, "PARTIAL"),
        ({"status": "FAILED", "error": "provider failed"}, 0, "FAILED"),
    ]
    for summary, returncode, expected in cases:
        monkeypatch.setattr("sys.argv", ["worker", "sync", "--force"])
        stdout = "noise before summary\n" + json.dumps(summary) + "\n"
        monkeypatch.setattr(worker.subprocess, "run", lambda *_args, _out=stdout, _rc=returncode, **_kwargs:
                            SimpleNamespace(returncode=_rc, stdout=_out, stderr=""))
        code = worker.main()
        rendered = capsys.readouterr().out
        assert f'"status": "{expected}"' in rendered
        assert code == (1 if expected == "FAILED" else 0)


def test_worker_sync_without_inner_status_is_not_success(monkeypatch, local_database, capsys):
    import scripts.worker as worker

    monkeypatch.setattr("sys.argv", ["worker", "sync", "--force"])
    monkeypatch.setattr(worker.subprocess, "run", lambda *_args, **_kwargs:
                        SimpleNamespace(returncode=0, stdout="", stderr=""))
    assert worker.main() == 0
    assert '"status": "PARTIAL"' in capsys.readouterr().out


def test_calendar_sql_uses_postgres_adapter_compatible_statements():
    from services.database import _PostgresConnection

    alias_sql = _PostgresConnection._sql(
        "INSERT INTO event_aliases(event_id,provider,provider_event_id,alias,event_type,source) "
        "VALUES(?,?,?,?,?,?) ON CONFLICT(event_id,provider,alias,event_type) DO NOTHING"
    )
    update_sql = _PostgresConnection._sql(
        "UPDATE events SET race=?,event_date=?,race_laps=? WHERE event_id=?"
    )
    assert "VALUES(%s,%s,%s,%s,%s,%s)" in alias_sql
    assert "ON CONFLICT(event_id,provider,alias,event_type) DO NOTHING" in alias_sql
    assert "race=%s,event_date=%s,race_laps=%s WHERE event_id=%s" in update_sql
    assert _PostgresConnection._sql("SAVEPOINT calendar_metadata_sync") == "SAVEPOINT calendar_metadata_sync"
