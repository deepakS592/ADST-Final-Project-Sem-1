from services.data_service import _event_id


def test_event_identity_ignores_display_name_variants():
    assert _event_id(2026, 20, "Brazilian Grand Prix") == _event_id(2026, 20, "São Paulo Grand Prix") == "2026-20"


def test_rolling_season_window_formula():
    for active, first in ((2026, 2020), (2027, 2021), (2028, 2022), (2029, 2023)):
        assert list(range(active - 6, active + 1)) == list(range(first, active + 1))


def test_season_api_keeps_unavailable_years_in_rolling_window(monkeypatch):
    import app as app_module

    monkeypatch.setattr(app_module, "season_catalog", lambda: {
        "seasons": [2029, 2027], "active_season": 2029, "active_season_state": "ACTIVE SEASON",
        "season_states": [{"season": 2029, "state": "ACTIVE SEASON"}, {"season": 2027, "state": "PRE-SEASON"}],
    })
    response = app_module.app.test_client().get("/api/seasons")
    assert response.status_code == 200
    assert response.json["seasons"] == list(range(2023, 2030))
    unavailable = next(row for row in response.json["season_states"] if row["season"] == 2028)
    assert unavailable["calendar_status"] == "UNAVAILABLE"
    assert unavailable["scheduled_races"] == 0


def test_duplicate_event_repair_rekeys_and_preserves_conflicting_data(tmp_path):
    import sqlite3
    from scripts.repair_duplicate_events import repair

    path = tmp_path / "events.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript("""
      CREATE TABLE events(event_id TEXT PRIMARY KEY,season INTEGER,round INTEGER,race TEXT,event_name TEXT,official_event_name TEXT,circuit TEXT,country TEXT,location TEXT,event_date TEXT,race_laps INTEGER);
      CREATE TABLE laps(id INTEGER PRIMARY KEY,event_id TEXT,Season INTEGER,Round INTEGER,Race TEXT,EventName TEXT,OfficialEventName TEXT,Circuit TEXT,Country TEXT,Location TEXT,EventDate TEXT,RaceLaps INTEGER,Driver TEXT,LapNumber INTEGER,LapTime REAL,TyreLife REAL,Compound TEXT);
      CREATE TABLE race_results(event_id TEXT,driver_id TEXT,position INTEGER,points REAL,PRIMARY KEY(event_id,driver_id));
    """)
    rows = [("old-a", "Brazilian Grand Prix"), ("old-b", "São Paulo Grand Prix")]
    for eid, name in rows:
        conn.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?,?,?)", (eid,2026,20,name,name,name,"Interlagos","Brazil","São Paulo","2026-11-08",71))
    conn.executemany("INSERT INTO laps(event_id,Season,Round,Race,EventName,OfficialEventName,Circuit,Country,Location,EventDate,RaceLaps,Driver,LapNumber,LapTime,TyreLife,Compound) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [
        ("old-a",2026,20,"Brazilian Grand Prix","Brazilian Grand Prix","Brazilian Grand Prix","Interlagos","Brazil","São Paulo","2026-11-08",71,"VER",1,90.0,1,"SOFT"),
        ("old-b",2026,20,"São Paulo Grand Prix","São Paulo Grand Prix","São Paulo Grand Prix","Interlagos","Brazil","São Paulo","2026-11-08",71,"VER",1,90.0,1,"SOFT"),
        ("old-b",2026,20,"São Paulo Grand Prix","São Paulo Grand Prix","São Paulo Grand Prix","Interlagos","Brazil","São Paulo","2026-11-08",71,"VER",2,91.0,2,"SOFT"),
    ])
    conn.executemany("INSERT INTO race_results VALUES(?,?,?,?)", [("old-a","VER",1,25),("old-b","VER",2,18)])
    conn.commit(); conn.close()
    result = repair(path)
    assert result["integrity_check"] == "ok"
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT event_id FROM events").fetchall() == [("2026-20",)]
    assert conn.execute("SELECT COUNT(*) FROM laps").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM event_aliases WHERE event_id='2026-20'").fetchone()[0] >= 2
    assert conn.execute("SELECT COUNT(*) FROM event_merge_archive").fetchone()[0] == 1
    conn.close()


def test_circuit_analysis_uses_five_events_not_calendar_year_window():
    import inspect
    from services import data_service

    source = inspect.getsource(data_service._circuit_analysis_cached)
    assert "ORDER BY e.event_date DESC,e.season DESC,e.round DESC LIMIT 5" in source


def test_track_image_frontend_has_failure_fallbacks():
    from pathlib import Path
    script = (Path(__file__).resolve().parents[1] / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert "img.onerror" in script
    assert "if (official && localUrl && localUrl !== url) { showImage(localUrl" in script
    assert "if (showInlineGps()) return;" in script
    assert "img.removeAttribute('src')" in script
    assert "geometry.points.length >= 2" in script
    assert "img.hidden = true; fallback.hidden = false" in script


def test_official_map_links_added_for_supported_historic_and_new_tracks():
    from services.data_service import track_asset_for_event

    assert "Turkey_Circuit.webp" in track_asset_for_event("Istanbul Park", 2027)["official_map_url"]
    assert "Portugal_Circuit.webp" in track_asset_for_event("Portimão", 2027)["official_map_url"]
    assert "Germany_Circuit_Hockenheim.webp" in track_asset_for_event("Hockenheim", 2019)["official_map_url"]
    assert "Russia_Circuit.webp" in track_asset_for_event("Sochi", 2021)["official_map_url"]
    madrid = track_asset_for_event("Madrid", 2026)
    assert "2026trackmadringdetailed.webp" in madrid["official_map_url"]
    assert track_asset_for_event("Madrid", 2025).get("official_map_url") is None
    assert track_asset_for_event("Kuala Lumpur", 2026)["slug"] == "sepang"
