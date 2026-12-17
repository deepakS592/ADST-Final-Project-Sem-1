from __future__ import annotations

import pandas as pd
import pytest

from services import backtesting_service as service


def _sample_laps() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {"Driver": "VER", "LapNumber": lap, "Stint": 1, "Compound": "MEDIUM", "TyreLife": lap}
            for lap in range(1, 20)
        ]
        + [
            {"Driver": "VER", "LapNumber": lap, "Stint": 2, "Compound": "HARD", "TyreLife": lap - 19}
            for lap in range(20, 58)
        ]
        + [
            {"Driver": "HAM", "LapNumber": lap, "Stint": 1, "Compound": "SOFT", "TyreLife": lap}
            for lap in range(1, 10)
        ]
    )


def _patch_source(monkeypatch, *, laps=None, event=None, participants=None, status="COMPLETED"):
    monkeypatch.setattr(service, "get_event", lambda event_id: event or {
        "event_id": "2025-01-test", "season": 2025, "race": "Test Grand Prix",
        "circuit": "Test Circuit", "race_laps": 57, "event_date": "2025-03-01",
    })
    monkeypatch.setattr(service, "classify_event_status", lambda _event: status)
    monkeypatch.setattr(service, "drivers_for_event", lambda _event_id: participants or [
        {"event_id": "2025-01-test", "driver_code": "VER", "driver_name": "Max Verstappen", "team": "Red Bull"},
    ])
    monkeypatch.setattr(service, "event_laps", lambda _event_id: laps if laps is not None else _sample_laps())


def test_historical_strategy_reconstructs_actual_stints_and_pit_lap(monkeypatch):
    _patch_source(monkeypatch)

    result = service.historical_strategy_for_driver("2025-01-test", "ver")

    assert result["analysis_type"] == "ACTUAL_HISTORICAL_STRATEGY"
    assert result["strategy"] == "MEDIUM → HARD"
    assert result["driver"] == "VER"
    assert result["team"] == "Red Bull"
    assert result["stop_count"] == 1
    assert result["pit_laps"] == [19]
    assert [stint["laps"] for stint in result["stints"]] == [19, 38]
    assert result["observed_laps"] == 57
    assert result["lap_coverage_percent"] == 100.0


def test_historical_strategy_requires_actual_event_participant(monkeypatch):
    _patch_source(monkeypatch)

    with pytest.raises(ValueError, match="actually participated"):
        service.historical_strategy_for_driver("2025-01-test", "NOR")


def test_historical_strategy_rejects_upcoming_event(monkeypatch):
    _patch_source(monkeypatch, status="UPCOMING")

    with pytest.raises(ValueError, match="completed races"):
        service.historical_strategy_for_driver("2025-01-test", "VER")


def test_historical_strategy_reports_missing_driver_laps(monkeypatch):
    _patch_source(monkeypatch, laps=pd.DataFrame(columns=["Driver", "LapNumber", "Stint", "Compound"]))

    with pytest.raises(ValueError, match="No recorded lap observations"):
        service.historical_strategy_for_driver("2025-01-test", "VER")
