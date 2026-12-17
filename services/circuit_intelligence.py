"""Event-specific circuit geometry from public TIF1 post-session telemetry."""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from typing import Any

import pandas as pd

from services.data_service import circuit_identity_key
from services.database import PROJECT_ROOT, connect, get_event

TIF1_SOURCE = "TIF1 / TracingInsights public telemetry (generated from FastF1-derived data)"
TIF1_REFERENCE = "https://github.com/TracingInsights/tif1"
TIF1_CACHE_DIR = PROJECT_ROOT / "cache" / "tif1"
TIF1_LICENSE_NOTE = (
    "Telemetry retrieved through TIF1 / TracingInsights and derived from upstream F1 timing data. "
    "TIF1 software is MIT-licensed; that license does not grant redistribution rights to upstream telemetry. "
    "Preserve source attribution and review upstream data terms before redistribution."
)


def _coordinate_rows(frame: Any) -> list[tuple[float, float]]:
    if frame is None:
        return []
    rows = []
    try:
        x_values, y_values = frame["X"], frame["Y"]
    except (KeyError, TypeError, IndexError):
        try:
            x_values, y_values = frame.get("X", []), frame.get("Y", [])
        except AttributeError:
            return []
    if hasattr(x_values, "to_list"):
        x_values = x_values.to_list()
    elif hasattr(x_values, "tolist"):
        x_values = x_values.tolist()
    if hasattr(y_values, "to_list"):
        y_values = y_values.to_list()
    elif hasattr(y_values, "tolist"):
        y_values = y_values.tolist()
    try:
        coordinates = zip(x_values, y_values)
    except TypeError:
        return []
    for x, y in coordinates:
        try:
            x_value, y_value = float(x), float(y)
        except (TypeError, ValueError):
            continue
        if math.isfinite(x_value) and math.isfinite(y_value) and (x_value != 0 or y_value != 0):
            rows.append((x_value, y_value))
    return rows


def _corner_records(corners: Any) -> list[dict[str, Any]]:
    if corners is None:
        return []
    if getattr(corners, "empty", False):
        return []
    if hasattr(corners, "to_dicts"):
        return corners.to_dicts()
    if hasattr(corners, "iterrows"):
        return [dict(record) for _, record in corners.iterrows()]
    if isinstance(corners, dict):
        return [corners]
    if isinstance(corners, (list, tuple)):
        return [dict(record) for record in corners if isinstance(record, dict)]
    return []


def _transform(points: list[tuple[float, float]], *, width: int = 600, height: int = 360, padding: int = 24):
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    min_x, max_x, min_y, max_y = min(xs), max(xs), min(ys), max(ys)
    scale = min((width - 2 * padding) / max(max_x - min_x, 1), (height - 2 * padding) / max(max_y - min_y, 1))
    used_width, used_height = (max_x - min_x) * scale, (max_y - min_y) * scale
    offset_x, offset_y = (width - used_width) / 2, (height - used_height) / 2
    return lambda point: [round(offset_x + (point[0] - min_x) * scale, 2), round(height - offset_y - (point[1] - min_y) * scale, 2)]


def geometry_payload(telemetry: Any, corners: Any = None) -> dict[str, Any]:
    """Convert a real session GPS trace into a bounded SVG-ready track path."""
    points = _coordinate_rows(telemetry)
    if len(points) < 30 or len(set(points)) < 10:
        raise ValueError("TIF1 telemetry did not contain enough distinct valid GPS samples.")
    project = _transform(points)
    path_points = [project(point) for point in points]
    # FastF1 X/Y coordinates are in metres. Estimate one-lap length from the
    # actual sampled path, retaining the raw telemetry-derived provenance.
    path_length_m = sum(
        math.hypot(points[index][0] - points[index - 1][0], points[index][1] - points[index - 1][1])
        for index in range(1, len(points))
    )
    turns = []
    if corners is not None:
        for corner in _corner_records(corners):
            try:
                location = project((float(corner["X"]), float(corner["Y"])))
            except (KeyError, TypeError, ValueError):
                continue
            turns.append({"number": str(corner.get("Number", "")), "letter": str(corner.get("Letter", "") or ""),
                          "x": location[0], "y": location[1]})
    return {"view_box": "0 0 600 360", "points": path_points, "start_finish": path_points[0], "turns": turns,
            "track_length_km": round(path_length_m / 1000.0, 3) if path_length_m > 1000 else None,
            "turn_count": len(turns) if turns else None,
            "pit_entry_exit": None, "drs_zones": [], "telemetry_samples": len(points),
            "telemetry_provider": "TIF1 / TracingInsights"}


def _svg_content(geometry: dict[str, Any], circuit: str) -> str:
    points = geometry["points"]
    path = " ".join(("M" if i == 0 else "L") + f"{point[0]} {point[1]}" for i, point in enumerate(points))
    turns = "".join(
        f'<g class="turn" tabindex="0" role="img" aria-label="Turn {re.sub("[^A-Za-z0-9 -]", "", t["number"] + t["letter"])}">'
        f'<title>Turn {t["number"]}{t["letter"]}</title><circle cx="{t["x"]}" cy="{t["y"]}" r="5" fill="#e6c952" stroke="#101318" stroke-width="2"/></g>'
        for t in geometry["turns"]
    )
    start_x, start_y = geometry["start_finish"]
    safe_title = re.sub(r"[^A-Za-z0-9 &-]", "", circuit)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 360" role="img" aria-label="TIF1 post-session GPS track trace for {safe_title}">'
            f'<title>{safe_title} · TIF1 / TracingInsights GPS trace</title><path d="{path}" fill="none" stroke="#f23845" stroke-width="9" stroke-linecap="round" stroke-linejoin="round"/>'
            f'<path d="M{start_x-7} {start_y-7}h14v14h-14z" fill="#f5f2ec" stroke="#101318" stroke-width="2"/>{turns}</svg>')


def store_event_layout(event_id: str, telemetry: Any, corners: Any = None, *, source: str = TIF1_SOURCE) -> dict[str, Any]:
    event = get_event(event_id)
    if not event:
        raise ValueError("Circuit geometry requires a known event.")
    geometry = geometry_payload(telemetry, corners)
    retrieved_at = datetime.now(timezone.utc).isoformat()
    geometry["event_metadata"] = {
        "event_id": str(event_id), "season": int(event["season"]),
        "circuit": str(event.get("circuit") or ""), "telemetry_sample_count": geometry["telemetry_samples"],
        "retrieved_at_utc": retrieved_at, "provider": "TIF1 / TracingInsights",
        "upstream_basis": "FastF1-derived public telemetry",
    }
    layout_id = f"{event_id}:tif1-trace"
    license_note = TIF1_LICENSE_NOTE
    svg = _svg_content(geometry, str(event.get("circuit") or "Circuit"))
    with connect() as connection:
        existing = connection.execute("SELECT geometry_json FROM circuit_layouts WHERE event_id=?", (str(event_id),)).fetchone()
        if existing:
            try:
                existing_geometry = json.loads(existing["geometry_json"])
                existing_points = existing_geometry.get("points") or []
                existing_samples = int(existing_geometry.get("telemetry_samples") or 0)
            except (TypeError, ValueError, json.JSONDecodeError):
                existing_points, existing_samples = [], 0
            if len(existing_points) >= 30 and len(set(map(tuple, existing_points))) >= 10 and existing_samples >= geometry["telemetry_samples"]:
                return {"layout_id": f"{event_id}:existing", "event_id": event_id,
                        "status": "EXISTING_LAYOUT_PRESERVED", "telemetry_samples": existing_samples,
                        "source": "existing valid layout", "source_url": None,
                        "license_note": "Existing validated layout retained; incoming sample set was not larger."}
        connection.execute(
            "INSERT INTO circuit_layouts(layout_id,event_id,circuit_key,season,round,layout_name,geometry_json,turns_json,svg_content,source,source_url,license_note,created_at_utc) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(event_id) DO UPDATE SET layout_id=excluded.layout_id,circuit_key=excluded.circuit_key,season=excluded.season,round=excluded.round,layout_name=excluded.layout_name,geometry_json=excluded.geometry_json,turns_json=excluded.turns_json,svg_content=excluded.svg_content,source=excluded.source,source_url=excluded.source_url,license_note=excluded.license_note,created_at_utc=excluded.created_at_utc",
            (layout_id, event_id, circuit_identity_key(event.get("circuit")), int(event["season"]), int(event["round"]),
             f"{event['season']} Round {event['round']} · {event.get('race') or 'Race'}", json.dumps(geometry), json.dumps(geometry["turns"]), svg,
             source, TIF1_REFERENCE, license_note, retrieved_at),
        )
    return {"layout_id": layout_id, "event_id": event_id, "status": "SESSION_TRACE_STORED", "turn_count": len(geometry["turns"]),
            "telemetry_samples": geometry["telemetry_samples"], "source": source, "source_url": TIF1_REFERENCE,
            "license_note": license_note}


def _tif1_session(tif1_module: Any, event: dict[str, Any]) -> tuple[Any, list[str]]:
    """Resolve by the database Grand Prix name first, then TIF1's round lookup."""
    year, round_number = int(event["season"]), int(event["round"])
    names = []
    for key in ("race", "event_name", "official_event_name"):
        value = str(event.get(key) or "").strip()
        if value and value not in names:
            names.append(value)
    failures = []
    for name in names:
        try:
            session = tif1_module.get_session(year, name, "Race")
            if session is not None:
                return session, failures
            failures.append(f"TIF1 returned no Race session for event name {name!r}.")
        except Exception as error:
            failures.append(f"event name {name!r}: {type(error).__name__}: {str(error)[:180]}")
    try:
        session = tif1_module.get_session(year, round_number, "Race")
        if session is not None:
            return session, failures
        failures.append(f"TIF1 returned no Race session for round {round_number}.")
    except Exception as error:
        failures.append(f"round {round_number}: {type(error).__name__}: {str(error)[:180]}")
    return None, failures


def refresh_event_layout(event_id: str, *, tif1_module=None) -> dict[str, Any]:
    """Fetch one completed TIF1 public race session; no FastF1 login is used."""
    event = get_event(event_id)
    if not event:
        raise ValueError("Race not found.")
    if int(event["season"]) < 2018:
        return {"event_id": event_id, "status": "UNAVAILABLE", "reason": "TIF1 historical race telemetry is supported from 2018 onward."}
    if tif1_module is None:
        try:
            import tif1 as tif1_module
        except ImportError as error:
            return {"event_id": event_id, "status": "UNAVAILABLE", "reason": f"TIF1 is not installed: {error}"}
        try:
            TIF1_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            # TIF1 owns caching and supports an in-memory config override. Do
            # not persist credentials or alter its user-level configuration.
            tif1_module.get_config().set("cache_dir", str(TIF1_CACHE_DIR))
        except Exception:
            # Cache setup is best-effort; TIF1 can still use its own default.
            pass
    session, lookup_failures = _tif1_session(tif1_module, event)
    if session is None:
        return {"event_id": event_id, "status": "UNAVAILABLE",
                "reason": "TIF1 could not resolve this race session. " + " | ".join(lookup_failures[-3:])}
    try:
        telemetry = session.get_fastest_lap_tel()
    except Exception as error:
        return {"event_id": event_id, "status": "UNAVAILABLE",
                "reason": f"TIF1 telemetry retrieval failed: {type(error).__name__}: {str(error)[:240]}"}
    try:
        if telemetry is None or len(telemetry) == 0:
            return {"event_id": event_id, "status": "UNAVAILABLE", "reason": "TIF1 returned no fastest-lap telemetry."}
    except TypeError:
        return {"event_id": event_id, "status": "UNAVAILABLE", "reason": "TIF1 returned telemetry without a usable row count."}
    corners = None
    try:
        info = session.get_circuit_info()
        corners = getattr(info, "corners", None) if info is not None else None
    except Exception:
        # Corner overlays are optional; valid GPS geometry remains useful.
        corners = None
    try:
        return store_event_layout(event_id, telemetry, corners)
    except (ValueError, KeyError, TypeError) as error:
        return {"event_id": event_id, "status": "UNAVAILABLE",
                "reason": f"TIF1 geometry validation failed: {str(error)[:240]}"}


def event_layout(event_id: str) -> dict[str, Any] | None:
    with connect() as connection:
        row = connection.execute("SELECT * FROM circuit_layouts WHERE event_id=?", (str(event_id),)).fetchone()
    if not row:
        return None
    result = dict(row)
    try: result["geometry"] = json.loads(result.pop("geometry_json"))
    except (TypeError, json.JSONDecodeError): result["geometry"] = None
    try: result["turns"] = json.loads(result.pop("turns_json"))
    except (TypeError, json.JSONDecodeError): result["turns"] = []
    result["status"] = "SESSION_TRACE_STORED"
    # Keep the persisted source identifier separate from a selected event that
    # may merely reference this layout as historical circuit geometry.
    result["source_event_id"] = str(result.get("event_id") or event_id)
    result["source_season"] = result.get("season")
    return result


def latest_circuit_layout(circuit: str, before_date: str, *, exclude_event_id: str | None = None) -> dict[str, Any] | None:
    """Return the latest stored real GPS layout for the same circuit before an event.

    This is a historical reference only, not a claim that the selected event's
    exact configuration was verified. The caller must preserve that label.
    """
    from services.data_service import circuit_identity_key
    key = circuit_identity_key(circuit)
    sql = "SELECT * FROM circuit_layouts WHERE circuit_key=? AND created_at_utc IS NOT NULL "           "AND event_id IN (SELECT event_id FROM events WHERE event_date < ?)"
    params: list[Any] = [key, str(before_date)[:10]]
    if exclude_event_id:
        sql += " AND event_id<>?"
        params.append(str(exclude_event_id))
    sql += " ORDER BY season DESC, round DESC LIMIT 1"
    with connect() as connection:
        row = connection.execute(sql, params).fetchone()
    if not row:
        return None
    result = dict(row)
    try: result["geometry"] = json.loads(result.pop("geometry_json"))
    except (TypeError, json.JSONDecodeError): result["geometry"] = None
    try: result["turns"] = json.loads(result.pop("turns_json"))
    except (TypeError, json.JSONDecodeError): result["turns"] = []
    result["status"] = "HISTORICAL_REFERENCE"
    result["source_event_id"] = str(result.get("event_id") or "")
    result["source_season"] = result.get("season")
    result["reference_note"] = "Historical reference; not event-specific. The selected event's exact circuit configuration is not independently verified."
    return result
