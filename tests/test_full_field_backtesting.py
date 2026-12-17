from services import backtesting_service


def test_full_field_backtest_aggregates_only_completed_driver_runs(monkeypatch):
    monkeypatch.setattr(backtesting_service, "get_event", lambda _event: {"event_id": "historic", "season": 2025})
    monkeypatch.setattr(backtesting_service, "classify_event_status", lambda _event: "COMPLETED")
    monkeypatch.setattr(backtesting_service, "drivers_for_event", lambda _event: [
        {"driver_code": "ONE"}, {"driver_code": "TWO"}, {"driver_code": "THREE"},
    ])
    def run(_event, driver):
        if driver == "THREE": raise ValueError("No compatible artifact")
        return {
            "event_id": "historic", "driver": driver,
            "absolute_stop_count_error": 0 if driver == "ONE" else 1,
            "strategy_sequence_similarity": 0.8 if driver == "ONE" else 0.6,
            "predicted_pit_laps": [25], "actual_pit_laps": [27],
        }
    monkeypatch.setattr(backtesting_service, "backtest_event", run)
    report = backtesting_service.backtest_event_field("historic")
    assert report["participants_expected"] == 3
    assert report["participants_evaluated"] == 2
    assert report["participants_unavailable"] == 1
    assert report["mean_absolute_stop_count_error"] == 0.5
    assert report["mean_strategy_sequence_similarity"] == 0.7
    assert report["mean_pit_window_deviation_laps"] == 2


def test_full_field_backtest_rejects_future_event(monkeypatch):
    monkeypatch.setattr(backtesting_service, "get_event", lambda _event: {"event_id": "future"})
    monkeypatch.setattr(backtesting_service, "classify_event_status", lambda _event: "UPCOMING")
    import pytest
    with pytest.raises(ValueError, match="completed events"):
        backtesting_service.backtest_event_field("future")


def test_season_backtest_aggregates_rolling_event_reports_without_claiming_race_times(monkeypatch):
    monkeypatch.setattr(backtesting_service, "events_for_season", lambda season: [
        {"event_id": "a", "season": season, "race": "A", "circuit": "North"},
        {"event_id": "b", "season": season, "race": "B", "circuit": "South"},
    ])
    monkeypatch.setattr(backtesting_service, "classify_event_status", lambda event: "COMPLETED")
    def run(event_id):
        return {"event": {"event_id": event_id, "circuit": "North" if event_id == "a" else "South"},
                "sample_size": 1, "drivers": [{"status": "COMPLETE", "driver": "AAA", "team": "Team A",
                                                "absolute_stop_count_error": 1}]}
    monkeypatch.setattr(backtesting_service, "backtest_event_field", run)
    result = backtesting_service.backtest_season(2025)
    assert (result["completed_events"], result["events_evaluated"], result["sample_size"]) == (2, 2, 2)
    assert result["by_driver"][0]["name"] == "AAA"
    assert len(result["by_circuit"]) == 2
    assert "not compared with official elapsed time" in result["note"]
