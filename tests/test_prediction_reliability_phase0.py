from __future__ import annotations

import csv
from datetime import date

import pytest
import pandas as pd

import services.database as database
from services import data_service


@pytest.fixture
def reliability_database(tmp_path, monkeypatch):
    path = tmp_path / "reliability.sqlite"
    monkeypatch.setattr(database, "DATABASE_PATH", path)
    database.initialize_schema()
    data_service.clear_circuit_analysis_cache()
    with database.connect() as connection:
        historical = [(2021, 56), (2022, 57), (2023, 57), (2024, 57), (2025, 57)]
        for year, laps in historical:
            connection.execute(
                "INSERT INTO events(event_id,season,round,race,circuit,event_date,race_laps,race_laps_source,season_status) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (f"bahrain-{year}", year, 1, "Bahrain Grand Prix", "Sakhir", f"{year}-03-01", laps,
                 "observed race timing", "historical"),
            )
        connection.execute(
            "INSERT INTO events(event_id,season,round,race,circuit,event_date,race_laps,season_status) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("bahrain-outer-layout", 2020, 1, "Bahrain Grand Prix", "Sakhir Outer Layout", "2020-03-01", 61, "historical"),
        )
        connection.execute(
            "INSERT INTO events(event_id,season,round,race,circuit,event_date,race_laps,season_status) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("sakhir-gp-2020", 2020, 16, "Sakhir Grand Prix", "Sakhir", "2020-12-06", 87, "historical"),
        )
        connection.execute(
            "INSERT INTO events(event_id,season,round,race,circuit,event_date,race_laps,season_status) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("bahrain-2027", 2027, 1, "Bahrain Grand Prix", "Sakhir", "2027-03-14", None, "upcoming"),
        )
        connection.execute(
            "INSERT INTO events(event_id,season,round,race,circuit,event_date,race_laps,race_laps_source,season_status) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            ("official-2028", 2028, 1, "Bahrain Grand Prix", "Sakhir", "2028-03-12", 58,
             "Official FIA event timetable", "upcoming"),
        )
        connection.execute(
            "INSERT INTO event_drivers(event_id,driver_code,driver_name,driver_number,team) VALUES (?,?,?,?,?)",
            ("bahrain-2025", "VER", "Max Verstappen", "1", "Red Bull Racing"),
        )
        connection.execute(
            "INSERT INTO event_drivers(event_id,driver_code,driver_name,driver_number,team) VALUES (?,?,?,?,?)",
            ("bahrain-2025", "LEC", "Charles Leclerc", "16", "Ferrari"),
        )
        connection.execute(
            "INSERT INTO laps(event_id,Season,Round,Race,Circuit,EventDate,Driver,DriverName,DriverNumber,Team,Compound,LapNumber,TyreLife,Stint,LapTime) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("bahrain-2025", 2025, 1, "Bahrain Grand Prix", "Sakhir", "2025-03-01", "VER", "Max Verstappen", "1", "Red Bull Racing", "SOFT", 1, 1, 1, 90.0),
        )
    data_service.clear_circuit_analysis_cache()
    yield path
    data_service.clear_circuit_analysis_cache()


def test_bahrain_2027_missing_official_distance_gets_labeled_estimate(reliability_database):
    event = database.get_event("bahrain-2027")
    result = data_service.race_distance_context(event)
    assert event["race_laps"] is None
    assert result["race_distance"] == 57
    assert result["race_distance_status"] == "ESTIMATED"
    assert result["race_distance_sample_size"] == 5
    assert result["race_distance_confidence"] == "HIGH"
    assert "same-event" in result["race_distance_source"]
    assert result["race_distance_uncertainty"]["observed_min_laps"] == 56


def test_calendar_import_persists_same_layout_estimate_and_provenance(reliability_database, tmp_path, monkeypatch):
    path = tmp_path / "calendar.csv"
    monkeypatch.setattr(data_service, "CALENDAR_UPDATES_PATH", path)
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=["Season", "Round", "Race", "Circuit", "Country", "Location", "EventDate", "RaceLaps", "RaceLapsSource"])
        writer.writeheader()
        writer.writerow({"Season": 2027, "Round": 2, "Race": "Bahrain Grand Prix", "Circuit": "Sakhir", "Country": "Bahrain", "Location": "Sakhir", "EventDate": "2027-03-21", "RaceLaps": "", "RaceLapsSource": ""})
    data_service.sync_calendar_metadata()
    event = database.get_event(data_service._event_id(2027, 2, "Bahrain Grand Prix"))
    assert event["race_laps"] == 57
    assert event["race_laps_source"].startswith("median of prior same-event")
    assert event["race_laps_sample_size"] == 5


def test_official_distance_overrides_any_historical_estimate(reliability_database):
    result = data_service.race_distance_context(database.get_event("official-2028"))
    assert result["race_distance"] == 58
    assert result["race_distance_status"] == "OFFICIAL"
    assert result["race_distance_source"] == "Official FIA event timetable"


def test_historical_participants_are_event_specific_and_future_choices_are_confirmed_only(reliability_database):
    historical = data_service.driver_options_for_event("bahrain-2025")
    assert historical["confirmed"] is True
    assert {row["driver_code"] for row in historical["drivers"]} == {"VER", "LEC"}
    future = data_service.driver_options_for_event("bahrain-2027")
    assert future["selection_type"] == "season_roster"
    assert len(future["drivers"]) == 22
    assert future["confirmed"] is False
    assert future["season_lineup_confirmed"] is True
    assert future["entries_available"] is False
    confirmed_only = data_service.driver_options_for_event("bahrain-2027", include_historical_candidates=True)
    assert confirmed_only["selection_type"] == "season_roster"
    assert len(confirmed_only["drivers"]) == 22
    assert confirmed_only["candidates"] == []


def test_calendar_completion_is_separate_from_observed_data_coverage(reliability_database):
    with database.connect() as connection:
        for round_number in range(1, 26):
            event_id = f"coverage-{round_number}"
            event_date = f"2026-01-{round_number:02d}"
            connection.execute(
                "INSERT INTO events(event_id,season,round,race,circuit,event_date,season_status) VALUES (?,?,?,?,?,?,?)",
                (event_id, 2026, round_number, f"Round {round_number}", "Coverage Circuit", event_date, "historical"),
            )
            if round_number <= 17:
                connection.execute(
                    "INSERT INTO laps(event_id,Season,Round,Race,EventDate,Driver,Compound,LapNumber,LapTime) VALUES (?,?,?,?,?,?,?,?,?)",
                    (event_id, 2026, round_number, f"Round {round_number}", event_date, "TST", "SOFT", 1, 90.0),
                )
    state = data_service.season_state(2026, on_date=date(2027, 1, 1))
    assert state["calendar_status"] == "COMPLETE"
    assert state["state"] == "DATA INCOMPLETE"
    assert (state["observed_races"], state["scheduled_races"], state["missing_race_observations"]) == (17, 25, 8)


def test_prediction_frontend_disables_missing_distance_and_labels_estimates():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    script = (root / "static" / "js" / "app.js").read_text(encoding="utf-8")
    template = (root / "templates" / "index.html").read_text(encoding="utf-8")
    assert "const validDistance = Number(state.event?.race_laps) > 0" in script
    assert "|| !validDistance" in script
    assert "· ESTIMATE" in script
    assert 'id="race-distance-note"' in template


@pytest.mark.parametrize(
    ("event", "expected_code"),
    [
        ({"event_id": "null-distance", "season": 2027, "round": 1, "race": "No History GP", "circuit": "No History Circuit", "event_date": "2027-03-14", "race_laps": None, "season_status": "upcoming"}, "RACE_DISTANCE_UNAVAILABLE"),
        ({"event_id": "valid-distance", "season": 2027, "round": 1, "race": "Bahrain Grand Prix", "circuit": "Sakhir", "event_date": "2027-03-14", "race_laps": 57, "race_laps_source": "official event timetable", "season_status": "upcoming"}, "DRIVER_NOT_CONFIRMED"),
    ],
)
def test_prediction_api_returns_structured_preflight_errors_before_feature_engineering(
    reliability_database, monkeypatch, event, expected_code,
):
    import app as app_module
    import services.prediction_service as prediction_service

    client = app_module.app.test_client()
    monkeypatch.setattr(app_module, "get_event", lambda _event_id: event)
    monkeypatch.setattr(app_module, "event_prediction_state", lambda *_args: {"state": "UPCOMING"})
    monkeypatch.setattr(prediction_service, "get_event", lambda _event_id: event)
    monkeypatch.setattr(prediction_service, "classify_event_status", lambda *_args: "UPCOMING")
    monkeypatch.setattr(prediction_service, "event_driver", lambda *_args: None)
    monkeypatch.setattr(prediction_service, "driver_laps_frame", lambda *_args, **_kwargs: pytest.fail("preflight failure reached feature input loading"))
    response = client.post("/api/predict", json={"event_id": event["event_id"], "driver": "VER", "fetch_weather": False})
    assert response.status_code == 400
    assert response.json["code"] == expected_code
    assert isinstance(response.json["details"], dict)
    if expected_code == "RACE_DISTANCE_UNAVAILABLE":
        assert response.json["details"]["race_distance_status"] == "UNAVAILABLE"




def test_confirmed_future_season_roster_is_separate_from_event_entries(reliability_database, tmp_path, monkeypatch):
    roster_path = tmp_path / "season_driver_rosters.csv"
    rows = [
        {
            "season": "2027", "driver_code": "ANT", "driver_name": "Kimi Antonelli",
            "driver_number": "12", "team": "Mercedes", "lineup_status": "confirmed",
            "entry_scope": "season_lineup", "driver_code_source": "observed_timing_code",
            "driver_number_source": "2026 timing observations", "source_name": "Formula1.com",
            "source_url": "https://www.formula1.com/example", "source_published_at": "2026-11-26T09:45:00Z",
            "verified_at": "2026-12-11", "event_entry_status": "not_separately_published",
        },
        {
            "season": "2027", "driver_code": "CAM", "driver_name": "Rafael Câmara",
            "driver_number": "", "team": "Haas F1 Team", "lineup_status": "confirmed",
            "entry_scope": "season_lineup", "driver_code_source": "project_internal_alias",
            "driver_number_source": "", "source_name": "Formula1.com",
            "source_url": "https://www.formula1.com/example", "source_published_at": "2026-11-26T09:45:00Z",
            "verified_at": "2026-12-11", "event_entry_status": "not_separately_published",
        },
    ]
    pd.DataFrame(rows).to_csv(roster_path, index=False)
    monkeypatch.setattr(data_service, "SEASON_DRIVER_ROSTERS_PATH", roster_path)
    with database.connect() as connection:
        connection.execute(
            "INSERT INTO laps(event_id,Season,Round,Race,EventDate,Driver,DriverName,DriverNumber,Team,Compound,LapNumber,LapTime) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("bahrain-2025", 2026, 1, "Bahrain GP", "2026-03-01", "ANT", "Kimi Antonelli", "12", "Mercedes", "SOFT", 1, 90.0),
        )

    options = data_service.driver_options_for_event("bahrain-2027", include_historical_candidates=True)

    assert options["selection_type"] == "season_roster"
    assert options["confirmed"] is False
    assert options["entries_available"] is False
    assert options["season_lineup_confirmed"] is True
    assert {row["driver_code"] for row in options["drivers"]} == {"ANT", "CAM"}
    antonelli = next(row for row in options["drivers"] if row["driver_code"] == "ANT")
    camara = next(row for row in options["drivers"] if row["driver_code"] == "CAM")
    assert antonelli["prediction_eligible"] is True
    assert camara["prediction_eligible"] is False
    assert "No historical Formula 1 lap data" in camara["prediction_eligibility_reason"]
    assert options["season_lineup_source"]["name"] == "Formula1.com"
    assert options["season_lineup_source"]["published_at"].startswith("2026-11-26")
    assert options["season_lineup_source"]["verified_at"] == "2026-12-11"
    assert options["candidates"] == []
    assert all("unconfirmed" in row["entry_status"] for row in options["candidates"])


def test_2027_season_roster_registry_contains_the_official_22_driver_grid():
    roster = pd.read_csv(data_service.SEASON_DRIVER_ROSTERS_PATH, keep_default_na=False)
    roster = roster[(roster["season"] == 2027) & (roster["lineup_status"] == "confirmed")]
    assert len(roster) == 22
    assert roster["driver_code"].nunique() == 22
    expected_by_team = {
        "Mercedes": {"Kimi Antonelli", "George Russell"},
        "Ferrari": {"Lewis Hamilton", "Charles Leclerc"},
        "Red Bull Racing": {"Max Verstappen", "Isack Hadjar"},
        "McLaren": {"Lando Norris", "Oscar Piastri"},
        "Racing Bulls": {"Liam Lawson", "Arvid Lindblad"},
        "Alpine": {"Pierre Gasly", "Franco Colapinto"},
        "Haas F1 Team": {"Oliver Bearman", "Rafael Câmara"},
        "Audi": {"Nico Hulkenberg", "Gabriel Bortoleto"},
        "Williams": {"Carlos Sainz", "Alex Albon"},
        "Aston Martin": {"Fernando Alonso", "Lance Stroll"},
        "Cadillac": {"Sergio Perez", "Valtteri Bottas"},
    }
    assert set(roster["team"]) == set(expected_by_team)
    for team, expected_drivers in expected_by_team.items():
        assert set(roster.loc[roster["team"] == team, "driver_name"]) == expected_drivers
    assert roster["source_published_at"].eq("2026-11-26T09:45:00Z").all()
    assert roster["event_entry_status"].eq("not_separately_published").all()


def test_season_roster_prediction_rejects_driver_without_prior_f1_laps(reliability_database, monkeypatch):
    import services.prediction_service as prediction_service

    event = {
        "event_id": "bahrain-2027", "season": 2027, "round": 1,
        "race": "Bahrain Grand Prix", "circuit": "Sakhir", "event_date": "2027-03-14",
        "race_laps": 57, "race_laps_source": "historical estimate", "season_status": "upcoming",
    }
    monkeypatch.setattr(prediction_service, "get_event", lambda _event_id: event)
    monkeypatch.setattr(prediction_service, "classify_event_status", lambda *_args: "UPCOMING")
    monkeypatch.setattr(prediction_service, "event_driver", lambda *_args: None)
    monkeypatch.setattr(prediction_service, "driver_options_for_event", lambda *_args, **_kwargs: {
        "selection_type": "season_roster",
        "drivers": [{
            "driver_code": "CAM", "prediction_eligible": False,
            "prediction_eligibility_reason": "No historical Formula 1 lap data is available before this event cutoff.",
        }],
        "candidates": [],
    })
    monkeypatch.setattr(
        prediction_service, "driver_laps_frame",
        lambda *_args, **_kwargs: pytest.fail("ineligible driver reached lap feature loading"),
    )

    with pytest.raises(prediction_service.PredictionValidationError) as error:
        prediction_service.predict_strategy("bahrain-2027", "CAM", fetch_weather=False, driver_selection="season_roster")

    assert error.value.code == "DRIVER_HISTORY_UNAVAILABLE"


def test_frontend_labels_season_roster_and_disables_prediction_without_driver_history():
    from pathlib import Path

    project_root = Path(__file__).resolve().parents[1]
    script = (project_root / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert "state.driverSelectionType = data.driver_selection?.type" in script
    assert "CONFIRMED SEASON LINEUP · EVENT ENTRY PENDING" in script
    assert "driverPredictionEligible = selectedDriver?.prediction_eligible !== false" in script
    assert "NO PRIOR F1 LAP HISTORY" in script
    template = (project_root / "templates" / "index.html").read_text(encoding="utf-8")
    assert 'id="driver-roster-source"' in template
    assert "lineupSourceLink.href = sourceUrl" in script
