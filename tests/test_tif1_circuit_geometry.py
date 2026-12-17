from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest

import services.database as database
from services import circuit_intelligence as circuit


@pytest.fixture
def tif1_database(tmp_path, monkeypatch):
    path = tmp_path / "tif1-geometry.sqlite"
    monkeypatch.setattr(database, "DATABASE_PATH", path)
    database.initialize_schema()
    return path


def _add_monaco_event():
    with database.connect() as connection:
        connection.execute(
            "INSERT INTO events(event_id,season,round,race,event_name,official_event_name,circuit,country,event_date,race_laps) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("2024-monaco", 2024, 8, "Monaco Grand Prix", "Monaco Grand Prix",
             "Formula 1 Grand Prix de Monaco 2024", "Circuit de Monaco", "Monaco", "2024-05-26", 78),
        )


def _telemetry(samples=585):
    angle = np.linspace(0, 2 * np.pi, samples, endpoint=False)
    return pd.DataFrame({"X": 1200 * np.cos(angle) + 2000, "Y": 800 * np.sin(angle) + 1500})


class _Session:
    def __init__(self, telemetry=None, corners=None, corner_error=False):
        self.telemetry = telemetry
        self.corners = corners
        self.corner_error = corner_error

    def get_fastest_lap_tel(self):
        return self.telemetry

    def get_circuit_info(self):
        if self.corner_error:
            raise RuntimeError("corner source unavailable")
        return SimpleNamespace(corners=self.corners)


def test_monaco_tif1_session_retrieval_stores_gps_corners_and_provenance(tif1_database):
    _add_monaco_event()
    corners = pd.DataFrame([
        {"Number": 1, "Letter": "", "X": 3200, "Y": 1500},
        {"Number": 2, "Letter": "A", "X": 2000, "Y": 2300},
    ])
    session = _Session(_telemetry(585), corners)
    tif1 = SimpleNamespace(get_session=Mock(return_value=session))

    result = circuit.refresh_event_layout("2024-monaco", tif1_module=tif1)

    assert result["status"] == "SESSION_TRACE_STORED"
    assert result["telemetry_samples"] == 585
    tif1.get_session.assert_called_once_with(2024, "Monaco Grand Prix", "Race")
    stored = circuit.event_layout("2024-monaco")
    assert stored["source"].startswith("TIF1 / TracingInsights")
    assert stored["source_url"] == circuit.TIF1_REFERENCE
    assert stored["geometry"]["event_metadata"]["event_id"] == "2024-monaco"
    assert stored["geometry"]["event_metadata"]["season"] == 2024
    assert stored["geometry"]["event_metadata"]["circuit"] == "Circuit de Monaco"
    assert len(stored["turns"]) == 2
    assert "TIF1 / TracingInsights GPS trace" in stored["svg_content"]
    assert "redistribution rights" in stored["license_note"]


def test_tif1_event_name_falls_back_to_supported_round_lookup(tif1_database):
    _add_monaco_event()
    session = _Session(_telemetry(80), corners=None)
    calls = []

    def get_session(year, event, session_name):
        calls.append((year, event, session_name))
        if isinstance(event, str):
            raise ValueError("event name not found")
        return session

    result = circuit.refresh_event_layout("2024-monaco", tif1_module=SimpleNamespace(get_session=get_session))
    assert result["status"] == "SESSION_TRACE_STORED"
    assert calls == [(2024, "Monaco Grand Prix", "Race"),
                     (2024, "Formula 1 Grand Prix de Monaco 2024", "Race"),
                     (2024, 8, "Race")]
    assert circuit.event_layout("2024-monaco")["turns"] == []


def test_tif1_missing_telemetry_invalid_coordinates_and_network_errors_are_reported(tif1_database):
    _add_monaco_event()
    no_tel = SimpleNamespace(get_session=Mock(return_value=_Session(None)))
    assert circuit.refresh_event_layout("2024-monaco", tif1_module=no_tel)["status"] == "UNAVAILABLE"

    invalid = pd.DataFrame({"X": [float("nan")] * 40, "Y": [float("inf")] * 40})
    bad_tel = SimpleNamespace(get_session=Mock(return_value=_Session(invalid)))
    result = circuit.refresh_event_layout("2024-monaco", tif1_module=bad_tel)
    assert result["status"] == "UNAVAILABLE"
    assert "validation failed" in result["reason"]

    def network_error(*_args):
        raise OSError("network offline")

    down = SimpleNamespace(get_session=network_error)
    result = circuit.refresh_event_layout("2024-monaco", tif1_module=down)
    assert result["status"] == "UNAVAILABLE"
    assert "network offline" in result["reason"]
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM circuit_layouts WHERE event_id='2024-monaco'").fetchone()[0] == 0


def test_tif1_does_not_overwrite_a_better_valid_layout_and_never_imports_fastf1(tif1_database, monkeypatch):
    _add_monaco_event()
    original = circuit.store_event_layout("2024-monaco", _telemetry(120))
    assert original["status"] == "SESSION_TRACE_STORED"

    def forbidden_import(name, *args, **kwargs):
        if name == "fastf1":
            raise AssertionError("FastF1 must not be imported for map retrieval")
        return real_import(name, *args, **kwargs)

    import builtins
    real_import = builtins.__import__
    monkeypatch.setattr(builtins, "__import__", forbidden_import)
    tif1 = SimpleNamespace(get_session=Mock(return_value=_Session(_telemetry(60))))
    result = circuit.refresh_event_layout("2024-monaco", tif1_module=tif1)
    assert result["status"] == "EXISTING_LAYOUT_PRESERVED"
    stored = circuit.event_layout("2024-monaco")
    assert stored["geometry"]["telemetry_samples"] == 120
    assert stored["source"].startswith("TIF1 / TracingInsights")


def test_polars_like_tif1_frames_and_corner_records_are_supported():
    class Series:
        def __init__(self, values): self.values = values
        def to_list(self): return self.values

    class Frame:
        def __init__(self, values): self.values = values
        def __getitem__(self, column): return Series(self.values[column])

    class Corners:
        empty = False
        def to_dicts(self): return [{"Number": 4, "Letter": "B", "X": 5000, "Y": 0}]

    frame = Frame({"X": [5000 * np.cos(a) for a in np.linspace(0, 2*np.pi, 60, endpoint=False)],
                   "Y": [3000 * np.sin(a) for a in np.linspace(0, 2*np.pi, 60, endpoint=False)]})
    payload = circuit.geometry_payload(frame, Corners())
    assert payload["telemetry_samples"] == 60
    assert payload["turn_count"] == 1
    assert payload["telemetry_provider"] == "TIF1 / TracingInsights"
