"""Persistence and conservative actual-versus-predicted summaries."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

from services.database import connect, event_laps, get_event
from services.data_service import classify_event_status


def store_prediction(payload: dict[str, Any]) -> str | None:
    event = payload.get("event") or {}
    driver = payload.get("driver") or {}
    result = payload.get("result") or {}
    strategy = result.get("expected_strategy") or {}
    event_id, driver_code = event.get("event_id"), driver.get("driver_code")
    if not event_id or not driver_code:
        return None
    prediction_id = uuid.uuid4().hex
    strategy_text = str(strategy.get("strategy") or payload.get("strategy") or "")
    predicted_tyres = [part.strip().upper() for part in strategy_text.replace("→", "->").split("->") if part.strip()]
    pit_laps = strategy.get("pit_laps") or payload.get("pit_laps") or []
    values = (
        prediction_id, str(event_id), int(event.get("season") or 0), str(driver_code).upper(),
        strategy.get("team") or result.get("team"), datetime.now(timezone.utc).isoformat(),
        result.get("training_cutoff_time_utc"), _json(predicted_tyres),
        _json(pit_laps),
        _int(strategy.get("stops") or len(pit_laps)),
        _float(strategy.get("estimated_race_time_seconds") or strategy.get("predicted_total_time") or strategy.get("total_time_seconds")),
        payload.get("model_id") or result.get("model_id"),
        _json({"training_data_rows": result.get("training_rows"), "historical_context": payload.get("historical_context")}),
        _json(payload.get("weather_context")),
    )
    with connect() as connection:
        connection.execute(
            "INSERT INTO predictions(prediction_id,event_id,season,driver_code,team,predicted_at_utc,information_cutoff_utc,predicted_tyres_json,pit_windows_json,stop_count,simulated_race_time,model_id,support_json,weather_assumptions_json) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", values,
        )
    return prediction_id


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def evaluate_event_predictions(event_id: str) -> dict[str, int]:
    """Compare stored predictions only after event completion and actual laps exist."""
    event = get_event(event_id)
    if not event or classify_event_status(event) != "COMPLETED":
        return {"evaluated": 0, "skipped": 0}
    laps = event_laps(event_id)
    rows = laps.to_dict(orient="records") if not laps.empty else []
    by_driver: dict[str, list[dict[str, Any]]] = {}
    for lap in rows:
        by_driver.setdefault(str(lap.get("Driver") or "").upper(), []).append(lap)
    evaluated = skipped = 0
    now = datetime.now(timezone.utc).isoformat()
    with connect() as connection:
        predictions = [dict(row) for row in connection.execute(
            "SELECT p.* FROM predictions p WHERE p.event_id=? AND NOT EXISTS (SELECT 1 FROM prediction_comparisons c WHERE c.prediction_id=p.prediction_id)",
            (str(event_id),),
        )]
        for prediction in predictions:
            driver_laps = sorted(by_driver.get(str(prediction["driver_code"]).upper(), []), key=lambda row: _int(row.get("LapNumber")) or 0)
            with connect() as lookup:
                driver_id_row = lookup.execute("SELECT driver_id FROM drivers WHERE UPPER(code)=? LIMIT 1", (str(prediction["driver_code"]).upper(),)).fetchone()
                driver_id = str(driver_id_row[0]) if driver_id_row else str(prediction["driver_code"]).casefold()
                normalized = [dict(row) for row in lookup.execute(
                    "SELECT l.lap_number AS LapNumber,l.position AS Position,l.lap_time AS LapTime FROM lap_observations l "
                    "LEFT JOIN drivers d ON d.driver_id=l.driver_id WHERE l.event_id=? AND (UPPER(d.code)=? OR UPPER(l.driver_id)=?) ORDER BY l.lap_number",
                    (str(event_id), str(prediction["driver_code"]).upper(), str(prediction["driver_code"]).upper()),
                )]
                observed_pits = [dict(row) for row in lookup.execute(
                    "SELECT lap FROM pit_stops WHERE event_id=? AND UPPER(driver_id) IN (?,?) ORDER BY lap",
                    (str(event_id), driver_id.upper(), str(prediction["driver_code"]).upper()),
                )]
            if not driver_laps and normalized:
                driver_laps = normalized
            if not driver_laps and not observed_pits:
                skipped += 1
                continue
            actual_stints: list[tuple[int, str]] = []
            grouped: dict[str, list[dict[str, Any]]] = {}
            for lap in driver_laps:
                stint = str(lap.get("Stint") or "1")
                grouped.setdefault(stint, []).append(lap)
            for stint_rows in grouped.values():
                compounds = [str(row.get("Compound") or "").upper() for row in stint_rows if row.get("Compound") and str(row.get("Compound")).upper() != "UNKNOWN"]
                if compounds:
                    actual_stints.append((min(_int(row.get("LapNumber")) or 0 for row in stint_rows), max(set(compounds), key=compounds.count)))
            actual_stints.sort()
            actual_tyres = [compound for _start, compound in actual_stints]
            actual_pit_laps = [_int(row.get("lap")) for row in observed_pits if _int(row.get("lap")) is not None]
            if not observed_pits and len(actual_stints) > 1:
                actual_pit_laps = [max(0, start - 1) for start, _compound in actual_stints[1:]]
            actual_stops = len(actual_pit_laps) if (observed_pits or len(actual_stints) > 1 or (driver_laps and driver_laps[0].get("Stint") is not None)) else None
            predicted_tyres = _parse(prediction.get("predicted_tyres_json"), [])
            predicted_pits = _parse(prediction.get("pit_windows_json"), [])
            predicted_stops = _int(prediction.get("stop_count"))
            deviations = []
            if isinstance(predicted_pits, list):
                for p, a in zip(predicted_pits, actual_pit_laps):
                    target = _int(p.get("lap") if isinstance(p, dict) else p)
                    if target is not None:
                        deviations.append(abs(target - a))
            connection.execute(
                "INSERT INTO prediction_comparisons(prediction_id,compared_at_utc,actual_stop_count,stop_count_error,actual_tyres_json,tyre_sequence_match,actual_pit_laps_json,pit_window_deviation_json,sample_size) VALUES(?,?,?,?,?,?,?,?,?)",
                (prediction["prediction_id"], now, actual_stops,
                 None if predicted_stops is None or actual_stops is None else abs(predicted_stops - actual_stops), _json(actual_tyres),
                 int(predicted_tyres == actual_tyres) if actual_tyres and predicted_tyres else None,
                 _json(actual_pit_laps), _json(deviations), len(driver_laps)),
            )
            connection.execute("UPDATE predictions SET actual_outcome_available=1 WHERE prediction_id=?", (prediction["prediction_id"],))
            evaluated += 1
    return {"evaluated": evaluated, "skipped": skipped}


def prediction_accuracy_summary() -> dict[str, Any]:
    with connect() as connection:
        rows = [dict(row) for row in connection.execute(
            "SELECT c.*,p.season,p.event_id,p.driver_code,p.team,p.model_id,p.predicted_tyres_json,e.circuit FROM prediction_comparisons c "
            "JOIN predictions p ON p.prediction_id=c.prediction_id LEFT JOIN events e ON e.event_id=p.event_id"
        )]
        total = int(connection.execute("SELECT COUNT(*) FROM predictions").fetchone()[0])
        pending = int(connection.execute("SELECT COUNT(*) FROM predictions WHERE actual_outcome_available=0").fetchone()[0])
    stop_errors = [float(row["stop_count_error"]) for row in rows if row.get("stop_count_error") is not None]
    tyre = [int(row["tyre_sequence_match"]) for row in rows if row.get("tyre_sequence_match") is not None]
    pit_deviations: list[float] = []
    for row in rows:
        pit_deviations.extend(float(x) for x in _parse(row.get("pit_window_deviation_json"), []) if _float(x) is not None)
    return {
        "sample_size": len(rows), "total_predictions": total, "evaluated_completed_races": len(rows),
        "pending_predictions": pending, "stop_count_samples": len(stop_errors),
        "stop_count_exact_accuracy": (sum(error == 0 for error in stop_errors) / len(stop_errors)) if stop_errors else None,
        "mean_absolute_stop_count_error": sum(stop_errors) / len(stop_errors) if stop_errors else None,
        "tyre_sequence_accuracy": sum(tyre) / len(tyre) if tyre else None,
        "pit_window_samples": len(pit_deviations),
        "mean_absolute_pit_window_deviation_laps": sum(pit_deviations) / len(pit_deviations) if pit_deviations else None,
        "by_season": _group(rows, "season"), "by_event": _group(rows, "event_id"),
        "by_circuit": _group(rows, "circuit"), "by_driver": _group(rows, "driver_code"),
        "by_team": _group(rows, "team"), "by_model": _group(rows, "model_id"),
        "by_strategy": _group(rows, "predicted_tyres_json"),
        "lap_time_prediction_error": {"available": False, "samples": 0, "reason": "Stored strategy predictions do not include comparable per-lap predictions."},
    }


def _group(rows: list[dict], column: str) -> list[dict[str, Any]]:
    result = []
    for value in sorted({row.get(column) for row in rows if row.get(column) is not None}, key=str):
        group = [row for row in rows if row.get(column) == value]
        errors = [float(row["stop_count_error"]) for row in group if row.get("stop_count_error") is not None]
        result.append({column: value, "sample_size": len(group),
                       "mean_absolute_stop_count_error": sum(errors) / len(errors) if errors else None})
    return result


def _parse(value: Any, fallback: Any) -> Any:
    try:
        return json.loads(value) if value is not None else fallback
    except (TypeError, json.JSONDecodeError):
        return fallback
