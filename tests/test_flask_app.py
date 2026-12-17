import app as app_module


def test_frontend_and_health_route_are_served_by_flask():
    client = app_module.app.test_client()
    response = client.get("/")
    assert response.status_code == 200
    assert b"PREDICT PIT STRATEGY" in response.data
    assert client.get("/api/health").json["database"] == "SQLite"


def test_next_event_and_event_context_endpoints_expose_race_weekend_context():
    client = app_module.app.test_client()
    focus = client.get("/api/next-event")
    assert focus.status_code == 200
    event = focus.json["event"]
    assert event["event_status"] in {"CURRENT", "UPCOMING"}
    assert "forecast_available" in focus.json
    context = client.get(f"/api/event-context/{event['event_id']}")
    assert context.status_code == 200
    assert context.json["race_status"] in {"CURRENT", "UPCOMING"}
    assert context.json["prediction_state"]["state"] in {"UPCOMING", "PRE_RACE", "IN_PROGRESS", "COMPLETED"}
    assert context.json["model_bundle"]["status"] in {"READY", "STALE", "MISSING", "BUILDING", "FAILED", "NOT_REQUIRED"}
    assert context.json["race_distance"] == event["race_laps"]
    assert isinstance(context.json["forecast"]["available"], bool)
    bundle_status = client.get(f"/api/bundle-status/{event['event_id']}")
    assert bundle_status.status_code == 200
    assert bundle_status.json["status"] == context.json["model_bundle"]["status"]
    state = client.get(f"/api/event-state/{event['event_id']}")
    assert state.status_code == 200
    assert state.json["state"] == context.json["prediction_state"]["state"]


def test_sync_status_api_exposes_incremental_sync_and_bundle_counts():
    payload = app_module.app.test_client().get("/api/sync-status")
    assert payload.status_code == 200
    assert {
        "sync_status", "last_successful_sync", "data_version", "new_events", "updated_events",
        "bundles_building", "bundles_ready", "bundles_stale", "bundles_failed",
    } <= payload.json.keys()


def test_race_and_driver_api_uses_sqlite_records():
    client = app_module.app.test_client()
    season = 2025
    events = client.get(f"/api/events?season={season}").json["events"]
    event = next(row for row in events if row["driver_count"] > 0)
    drivers = client.get(f"/api/drivers?event_id={event['event_id']}").json["drivers"]
    assert drivers
    assert all(item["driver_code"] for item in drivers)


def test_upcoming_driver_choices_only_show_confirmed_season_lineup():
    client = app_module.app.test_client()
    events = client.get("/api/events?season=2027").json["events"]
    upcoming = next(event for event in events if event["season_status"] == "upcoming")
    choices = client.get(f"/api/drivers?event_id={upcoming['event_id']}").json
    assert choices["selection_type"] == "season_roster"
    assert choices["confirmed"] is False
    assert choices["entries_available"] is False
    assert choices["season_lineup_confirmed"] is True
    assert len(choices["drivers"]) == 22
    assert all(driver["event_entry_confirmed"] is False for driver in choices["drivers"])
    assert all("event-specific entry not separately published" in driver["entry_status"] for driver in choices["drivers"])
    confirmed_only = client.get(f"/api/drivers?event_id={upcoming['event_id']}&include_historical=1").json
    assert confirmed_only["candidates"] == []


def test_upcoming_event_cannot_be_backtested():
    client = app_module.app.test_client()
    events = client.get("/api/events?season=2027").json["events"]
    upcoming = next(event for event in events if event["season_status"] == "upcoming")
    response = client.post("/api/backtest", json={"event_id": upcoming["event_id"], "driver": "VER"})
    assert response.status_code == 400
    assert "completed races" in response.json["error"]


def test_invalid_prediction_input_is_rejected():
    client = app_module.app.test_client()
    response = client.post("/api/predict", json={"event_id": "", "driver": ""})
    assert response.status_code == 400


def test_nonparticipant_cannot_be_predicted(monkeypatch):
    import services.prediction_service as prediction_service

    client = app_module.app.test_client()
    year = client.get("/api/seasons").json["seasons"][0]
    event = client.get(f"/api/events?season={year}").json["events"][0]
    monkeypatch.setattr(app_module, "event_prediction_state", lambda *args: {"state": "PRE_RACE"})
    monkeypatch.setattr(prediction_service, "classify_event_status", lambda *args: "COMPLETED")
    monkeypatch.setattr(prediction_service, "event_driver", lambda *args: None)
    monkeypatch.setattr(prediction_service, "_all_laps", lambda: __import__("pandas").DataFrame([{"event_id": "different-event", "Driver": "VER"}]))
    response = client.post("/api/predict", json={"event_id": event["event_id"], "driver": "VER", "fetch_weather": False})
    assert response.status_code == 400
    assert response.json["code"] == "DRIVER_NOT_CONFIRMED"


def test_prediction_endpoint_returns_visualization_payload(monkeypatch):
    client = app_module.app.test_client()
    payload = {
        "event": {"race": "Test Grand Prix", "season": 2024},
        "result": {"analysis_mode": "PRE-RACE", "expected_strategy": {"strategy": "MEDIUM → HARD", "pit_laps": [24], "stint_lengths": [24, 29]}, "race_distance": 53, "confidence_score": 61, "model_metrics": {}},
        "timeline": [{"compound": "MEDIUM", "start_lap": 1, "end_lap": 24}],
        "strategy_support": [], "historical_track": {}, "tyre_performance": [], "historical_weather": {},
    }
    monkeypatch.setattr(app_module, "predict_strategy", lambda *args, **kwargs: payload)
    response = client.post("/api/predict", json={"event_id": "any-id", "driver": "VER"})
    assert response.status_code == 200
    assert response.json["result"]["expected_strategy"]["pit_laps"] == [24]
    assert response.json["timeline"]


def test_prediction_endpoint_locks_in_progress_and_completed_events_with_actual_laps(monkeypatch):
    import pytest

    client = app_module.app.test_client()
    monkeypatch.setattr(app_module, "get_event", lambda event_id: {"event_id": event_id})
    monkeypatch.setattr(app_module, "predict_strategy", lambda *args, **kwargs: pytest.fail("locked event reached predictor"))
    class ActualLapConnection:
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def execute(self, *_args): return self
        def fetchone(self): return (1,)
    for state, message in (
        ("IN_PROGRESS", "RACE IN PROGRESS — PRE-RACE PREDICTION LOCKED"),
        ("COMPLETED", "ACTUAL RACE DATA EXISTS — USE HISTORICAL STRATEGY VIEW"),
    ):
        monkeypatch.setattr(app_module, "event_prediction_state", lambda event, state=state: {"state": state})
        if state == "COMPLETED":
            monkeypatch.setattr(app_module, "connect", ActualLapConnection)
        response = client.post("/api/predict", json={"event_id": "locked-event", "driver": "VER"})
        assert response.status_code == 409
        assert response.json["error"] == message


def test_prediction_endpoint_allows_ready_upcoming_and_pre_race_events(monkeypatch):
    client = app_module.app.test_client()
    calls = []
    monkeypatch.setattr(app_module, "get_event", lambda event_id: {"event_id": event_id})
    monkeypatch.setattr(app_module, "predict_strategy", lambda event_id, driver, **kwargs: calls.append((event_id, driver)) or {"strategy": "MEDIUM → HARD"})
    for state in ("UPCOMING", "PRE_RACE"):
        monkeypatch.setattr(app_module, "event_prediction_state", lambda event, state=state: {"state": state, "pre_race_allowed": True})
        response = client.post("/api/predict", json={"event_id": "ready-event", "driver": "VER"})
        assert response.status_code == 200
        assert response.json["strategy"] == "MEDIUM → HARD"
    assert calls == [("ready-event", "VER"), ("ready-event", "VER")]


def test_backtest_endpoint_rejects_missing_selection():
    response = app_module.app.test_client().post("/api/backtest", json={})
    assert response.status_code == 400
