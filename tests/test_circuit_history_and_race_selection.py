from __future__ import annotations

import pytest

import services.database as database
from services import data_service


@pytest.fixture
def race_database(tmp_path, monkeypatch):
    path = tmp_path / "race-history.sqlite"
    monkeypatch.setattr(database, "DATABASE_PATH", path)
    database.initialize_schema()
    data_service.clear_circuit_analysis_cache()
    with database.connect() as connection:
        for year in range(2010, 2018):
            event_id = f"sepang-{year}"
            race = f"Sepang Race {year}"
            event_date = f"{year}-04-10"
            connection.execute(
                "INSERT INTO events(event_id,season,round,race,circuit,country,event_date,race_laps) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (event_id, year, 1, race, "Sepang International Circuit", "Malaysia", event_date, 4),
            )
            for lap, compound, stint, age in (
                (1, "SOFT", 1, 1), (2, "SOFT", 1, 2),
                (3, "MEDIUM", 2, 1), (4, "MEDIUM", 2, 2),
            ):
                connection.execute(
                    "INSERT INTO laps(event_id,Season,Round,Race,Circuit,EventDate,RaceLaps,Driver,"
                    "DriverName,DriverNumber,Team,Compound,LapNumber,TyreLife,Stint,LapTime) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (event_id, year, 1, race, "Sepang International Circuit", event_date, 4,
                     "VER", "Max Verstappen", "1", "Red Bull Racing", compound, lap, age, stint,
                     90.0 + age + year / 1000),
                )
            connection.execute(
                "INSERT INTO pit_transitions(season,round,race,circuit,driver,pit_lap,race_laps,previous_tyre,new_tyre) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (year, 1, race, "Sepang International Circuit", "VER", 2, 4, "SOFT", "MEDIUM"),
            )

        # Deliberately store a row on the cutoff date and one future row.
        for event_id, year, event_date in (
            ("cutoff-race", 2016, "2016-04-10"),
            ("future-race", 2028, "2028-04-10"),
        ):
            connection.execute(
                "INSERT INTO events(event_id,season,round,race,circuit,country,event_date,race_laps) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (event_id, year, 2, event_id, "Other Circuit", "Malaysia", event_date, 4),
            )
            connection.execute(
                "INSERT INTO laps(event_id,Season,Round,Race,Circuit,EventDate,RaceLaps,Driver,Compound,LapNumber,TyreLife,Stint,LapTime) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (event_id, year, 2, event_id, "Other Circuit", event_date, 4,
                 "VER", "SOFT", 1, 1, 1, 91.0),
            )

        # A future calendar event has metadata only; no race or driver observations.
        connection.execute(
            "INSERT INTO events(event_id,season,round,race,circuit,country,location,event_date,race_laps,season_status) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("2027-sepang", 2027, 1, "Future Malaysian Grand Prix", "Sepang International Circuit",
             "Malaysia", "Kuala Lumpur", "2027-12-05", 56, "upcoming"),
        )
    data_service.clear_circuit_analysis_cache()
    yield path
    data_service.clear_circuit_analysis_cache()


def test_circuit_history_selects_five_latest_strictly_before_cutoff(race_database):
    result = data_service.circuit_analysis("Sepang International Circuit", before="2016-04-10")

    assert [race["season"] for race in result["races"]] == [2015, 2014, 2013, 2012, 2011]
    assert result["coverage"]["race_count"] == 5
    assert result["coverage"]["lap_count"] == 20
    assert result["coverage"]["stint_count"] == 10
    assert result["coverage"]["pit_transition_count"] == 5
    assert result["coverage"]["tyre_observation_count"] == 20
    assert result["coverage"]["latest_race_date"] == "2015-04-10"


def test_circuit_analysis_returns_rounded_tyre_performance_from_sqlite(race_database):
    result = data_service.circuit_analysis("Sepang International Circuit", before="2016-04-10")

    performance = {row["compound"]: row for row in result["tyre_performance"]}
    assert set(performance) == {"SOFT", "MEDIUM"}
    assert performance["SOFT"] == {
        "compound": "SOFT", "mean_tyre_age": 1.5, "mean_lap_time": 93.513,
        "best_lap_time": 93.011, "sample_laps": 10, "event_count": 5,
    }
    assert performance["MEDIUM"]["mean_tyre_age"] == 1.5
    assert performance["MEDIUM"]["sample_laps"] == 10


def test_explicit_target_event_exclusion_and_fewer_than_five_are_reported(race_database):
    result = data_service.circuit_analysis(
        "Sepang", before="2018-01-01", exclude_event_id="sepang-2017",
    )
    assert [race["season"] for race in result["races"]] == [2016, 2015, 2014, 2013, 2012]
    assert "sepang-2017" not in result["event_ids_used"]

    with database.connect() as connection:
        for year in range(2020, 2023):
            event_id = f"short-{year}"
            connection.execute(
                "INSERT INTO events(event_id,season,round,race,circuit,event_date) VALUES (?,?,?,?,?,?)",
                (event_id, year, 1, f"Short Track {year}", "Short Track", f"{year}-03-01"),
            )
            connection.execute(
                "INSERT INTO laps(event_id,Season,Round,Race,Circuit,EventDate,Driver,Compound,LapNumber) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (event_id, year, 1, f"Short Track {year}", "Short Track", f"{year}-03-01", "VER", "SOFT", 1),
            )
    data_service.clear_circuit_analysis_cache()
    short = data_service.circuit_analysis("Short Track", before="2024-01-01")
    assert short["coverage"]["race_count"] == 3
    assert short["coverage"]["message"] == "Only 3 circuit races available"


def test_auxiliary_history_supplies_laps_pits_and_observed_stop_strategies_without_tyres(race_database):
    with database.connect() as connection:
        connection.execute("DELETE FROM pit_transitions WHERE circuit='Sepang International Circuit'")
        connection.execute("DELETE FROM laps WHERE Circuit='Sepang International Circuit'")
        connection.execute("DELETE FROM events WHERE circuit='Sepang International Circuit' AND season<2020")
        for year in range(2012, 2018):
            event_id = f"legacy-sepang-{year}"
            race = f"Malaysian Grand Prix {year}"
            event_date = f"{year}-03-25"
            connection.execute(
                "INSERT INTO events(event_id,season,round,race,circuit,country,event_date,race_laps) VALUES (?,?,?,?,?,?,?,?)",
                (event_id, year, 2, race, "Sepang International Circuit", "Malaysia", event_date, 56),
            )
            for driver, stint, lap in (("HAMILTON", 1, 1), ("VETTEL", 1, 1), ("VETTEL", 2, 2)):
                connection.execute(
                    "INSERT INTO circuit_history_laps(event_id,season,round,race,circuit,event_date,race_laps,driver,lap_number,lap_time,compound,stint,source) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (event_id, year, 2, race, "Sepang International Circuit", event_date, 56,
                     driver, lap, 100.0 + lap, "UNKNOWN", stint, "Jolpica F1 API"),
                )
            connection.execute(
                "INSERT INTO circuit_history_pit_stops(event_id,driver,pit_lap,stop_number,source) VALUES (?,?,?,?,?)",
                (event_id, "VETTEL", 20, 1, "Jolpica F1 API"),
            )

    data_service.clear_circuit_analysis_cache()
    result = data_service.circuit_analysis("Sepang", before="2026-10-04")

    assert [race["season"] for race in result["races"]] == [2017, 2016, 2015, 2014, 2013]
    assert result["coverage"]["lap_count"] == 15
    assert result["coverage"]["stint_count"] == 15
    assert result["coverage"]["pit_transition_count"] == 5
    assert result["coverage"]["tyre_observation_count"] == 0
    assert result["tyre_performance"] == []
    assert result["tyre_degradation"] == []
    assert result["strategy_distribution"]
    assert all(row["basis"] == "observed_pit_stop_count" for row in result["strategy_distribution"])
    assert result["strategy_distribution_source"].startswith("Observed pit-stop counts")


def test_imported_calendar_metadata_adds_future_season_without_entrants(race_database, tmp_path, monkeypatch):
    import calendar_import

    path = tmp_path / "calendar_updates.csv"
    monkeypatch.setattr(calendar_import, "CALENDAR_UPDATES_PATH", path)
    monkeypatch.setattr(data_service, "CALENDAR_UPDATES_PATH", path)
    monkeypatch.setattr(calendar_import, "_fastf1_rows", lambda year: [])

    class FakeClient:
        rows = [{
            "season": "2027", "round": "1", "raceName": "Australian Grand Prix",
            "date": "2027-03-14", "url": "https://example.test/race",
            "Circuit": {"circuitName": "Albert Park Grand Prix Circuit", "Location": {
                "locality": "Melbourne", "country": "Australia",
            }},
        }]

        def fetch_schedule(self, year):
            assert year == 2027
            return self.rows

    client = FakeClient()
    result = calendar_import.update_calendar([2027], client=client)
    # Round 1 already has canonical identity and metadata; refresh updates it in place.
    assert result["upcoming_events_added_to_database"] == 0
    assert 2027 in data_service.seasons()
    event = data_service.events_for_season(2027)[0]
    assert event["event_id"] == "2027-sepang"
    assert event["event_status"] == "UPCOMING"
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM laps WHERE event_id=?", (event["event_id"],)).fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM event_drivers WHERE event_id=?", (event["event_id"],)).fetchone()[0] == 0

    # A refreshed non-empty schedule replaces stale future metadata for that season.
    client.rows = [{**client.rows[0], "raceName": "Australian GP", "date": "2027-03-21"}]
    calendar_import.update_calendar([2027], client=client)
    refreshed = data_service.events_for_season(2027)
    assert [row["race"] for row in refreshed] == ["Australian GP"]
    assert refreshed[0]["event_date"] == "2027-03-21"

    # Empty sources preserve the last known calendar snapshot.
    client.rows = []
    empty_refresh = calendar_import.update_calendar([2027], client=client)
    assert empty_refresh["source_rows_fetched"] == 0
    assert [row["race"] for row in data_service.events_for_season(2027)] == ["Australian GP"]


def test_future_season_without_event_laps_uses_available_circuit_history_and_local_map(race_database):
    from app import app

    client = app.test_client()
    events = client.get("/api/events?season=2027&status=available")
    assert events.status_code == 200
    assert [event["event_id"] for event in events.json["events"]] == ["2027-sepang"]

    context = client.get("/api/event-context/2027-sepang")
    assert context.status_code == 200
    assert context.json["race_status"] == "UPCOMING"
    assert context.json["circuit_analysis"]["coverage"]["race_count"] == 5
    assert context.json["circuit_analysis"]["tyre_performance"]
    assert context.json["track"]["url"] is None
    assert context.json["track"]["status"] == "HISTORICAL_LAYOUT_UNVERIFIED"
    assert context.json["analysis_availability"]["track_history"] is True
    assert context.json["driver_selection"]["confirmed"] is False
    assert context.json["driver_selection"]["type"] == "season_roster"
    assert context.json["driver_selection"]["season_lineup_confirmed"] is True
    assert context.json["driver_selection"]["confirmed"] is False
    assert len(context.json["drivers"]) == 22
    assert all(driver["event_entry_confirmed"] is False for driver in context.json["drivers"])
    assert context.json["historical_candidates"] == []
    assert context.json["driver_selection"]["confirmed"] is False
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM laps WHERE event_id='2027-sepang'").fetchone()[0] == 0
    assert "outside the bundled map's documented layout era" in context.json["track"]["reason"]


def test_track_analysis_is_present_in_main_page_before_driver_selection(race_database):
    from app import app

    html = app.test_client().get("/").get_data(as_text=True)
    assert 'id="track-intelligence"' in html
    assert 'id="circuit-history-years"' in html
    assert 'id="driver-select"' in html
    assert '<section class="track-intelligence" id="track-intelligence"' in html


def test_unknown_event_season_filter_is_graceful(race_database):
    from app import app

    response = app.test_client().get("/api/events?season=2099&status=available")
    assert response.status_code == 200
    assert response.json["events"] == []


def test_event_specific_tif1_geometry_api_and_honest_unavailable_state(race_database):
    import numpy as np
    import pandas as pd
    from services.circuit_intelligence import store_event_layout
    from app import create_app

    client = create_app(initialize_data=False).test_client()
    missing = client.get("/api/circuit-layout/sepang-2010")
    assert missing.status_code == 404
    assert missing.json["status"] == "UNAVAILABLE"
    angles = np.linspace(0, 2 * np.pi, 60, endpoint=False)
    telemetry = pd.DataFrame({"X": 1200 * np.cos(angles) + 2000, "Y": 800 * np.sin(angles) + 1500})
    corners = pd.DataFrame([{"Number": 1, "Letter": "", "X": 3200, "Y": 1500}])
    stored = store_event_layout("sepang-2010", telemetry, corners)
    assert stored["status"] == "SESSION_TRACE_STORED"
    response = client.get("/api/circuit-layout/sepang-2010")
    assert response.status_code == 200
    assert response.json["geometry"]["telemetry_samples"] == 60
    assert len(response.json["turns"]) == 1
    svg = client.get("/api/circuit-layout/sepang-2010/svg")
    assert svg.status_code == 200
    assert b"TIF1 post-session GPS track trace" in svg.data
    assert "review upstream data terms" in response.json["license_note"]


def test_calendar_metadata_imports_past_seasons_without_fabricating_lap_data(race_database, tmp_path, monkeypatch):
    path = tmp_path / "all_year_calendar.csv"
    monkeypatch.setattr(data_service, "CALENDAR_UPDATES_PATH", path)
    pd = __import__("pandas")
    pd.DataFrame([{
        "Season": 1950, "Round": 1, "Race": "British Grand Prix",
        "OfficialEventName": "British Grand Prix", "Circuit": "Silverstone",
        "Country": "United Kingdom", "Location": "Silverstone",
        "EventDate": "1950-05-13", "RaceLaps": 70,
    }]).to_csv(path, index=False)

    inserted = data_service.sync_calendar_metadata(refreshed_seasons=[1950])
    assert inserted == 1
    event = data_service.events_for_season(1950)[0]
    assert event["race"] == "British Grand Prix"
    assert event["event_status"] == "COMPLETED"
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM laps WHERE event_id=?", (event["event_id"],)).fetchone()[0] == 0


def test_fastf1_geometry_includes_derived_track_details():
    import numpy as np
    import pandas as pd
    from services.circuit_intelligence import geometry_payload

    angles = np.linspace(0, 2 * np.pi, 80, endpoint=False)
    telemetry = pd.DataFrame({"X": 5000 * np.cos(angles), "Y": 3000 * np.sin(angles)})
    corners = pd.DataFrame([{"Number": 1, "Letter": "", "X": 5000.0, "Y": 0.0}])
    result = geometry_payload(telemetry, corners)
    assert result["track_length_km"] > 0
    assert result["turn_count"] == 1
    assert result["telemetry_samples"] == 80
