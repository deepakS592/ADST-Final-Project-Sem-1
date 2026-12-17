"""Event and season coverage matrix based only on records actually stored."""

from __future__ import annotations

from datetime import date
from typing import Any

from services.database import connect


def _cell(count: int, *, expected: bool = True, unsupported: bool = False, note: str | None = None) -> dict[str, Any]:
    if not expected:
        status = "not_applicable"
    elif count:
        status = "available"
    elif unsupported:
        status = "historical_source_not_supported"
    else:
        status = "unavailable"
    return {"status": status, "records": int(count), "note": note}


def season_coverage(season: int, *, on_date: date | None = None) -> dict[str, Any]:
    """Return per-race and aggregate coverage without filling missing observations."""
    if on_date is None:
        from services.data_service import app_today
        on_date = app_today()
    today = on_date.isoformat()
    with connect() as connection:
        rows = [dict(row) for row in connection.execute(
            "SELECT e.event_id,e.season,e.round,e.race,e.circuit,e.event_date,e.race_laps,"
            "(SELECT COUNT(*) FROM laps l WHERE l.event_id=e.event_id) AS lap_rows,"
            "(SELECT COUNT(*) FROM circuit_history_laps h WHERE h.event_id=e.event_id) AS legacy_lap_rows,"
            "(SELECT COUNT(*) FROM lap_observations h WHERE h.event_id=e.event_id) AS provider_lap_rows,"
            "(SELECT COUNT(*) FROM event_drivers d WHERE d.event_id=e.event_id) AS participant_count,"
            "(SELECT COUNT(*) FROM pit_transitions p WHERE p.season=e.season AND p.round=e.round AND p.race=e.race) AS imported_pit_rows,"
            "(SELECT COUNT(*) FROM circuit_history_pit_stops p WHERE p.event_id=e.event_id) AS legacy_pit_rows,"
            "(SELECT COUNT(*) FROM pit_stops p WHERE p.event_id=e.event_id) AS provider_pit_rows,"
            "(SELECT COUNT(*) FROM race_results r WHERE r.event_id=e.event_id) AS result_rows,"
            "(SELECT COUNT(*) FROM qualifying_results q WHERE q.event_id=e.event_id) AS qualifying_rows,"
            "(SELECT COUNT(*) FROM weather_observations w WHERE w.event_id=e.event_id) AS weather_rows,"
            "(SELECT COUNT(*) FROM laps t WHERE t.event_id=e.event_id AND UPPER(t.Compound) IN ('SOFT','MEDIUM','HARD','INTERMEDIATE','WET')) + "
            "(SELECT COUNT(*) FROM circuit_history_laps t WHERE t.event_id=e.event_id AND UPPER(t.compound) IN ('SOFT','MEDIUM','HARD','INTERMEDIATE','WET')) AS tyre_rows "
            "FROM events e WHERE e.season=? ORDER BY e.event_date,e.round,e.race",
            (int(season),),
        )]
    event_results: list[dict[str, Any]] = []
    for row in rows:
        future = bool(row.get("event_date") and str(row["event_date"])[:10] > today)
        lap_rows = int(row.get("lap_rows") or 0)
        legacy_laps = int(row.get("legacy_lap_rows") or 0)
        provider_laps = int(row.get("provider_lap_rows") or 0)
        pit_rows = int(row.get("imported_pit_rows") or 0) + int(row.get("legacy_pit_rows") or 0) + int(row.get("provider_pit_rows") or 0)
        tyres = int(row.get("tyre_rows") or 0)
        weather = int(row.get("weather_rows") or 0)
        year = int(row["season"])
        event = {
            "event_id": row["event_id"], "season": year, "round": row["round"],
            "race": row["race"], "circuit": row["circuit"], "event_date": row["event_date"],
            "calendar": _cell(1),
            "event_entries": _cell(int(row.get("participant_count") or 0), expected=not future),
            "race_laps": _cell(lap_rows + legacy_laps + provider_laps, expected=not future),
            "pit_stops": _cell(
                pit_rows, expected=not future, unsupported=not future and year < 2011,
                note="Jolpica pit-stop coverage starts in 2011; older rows may exist from other sources." if year < 2011 else None,
            ),
            "tyre_compounds": _cell(
                tyres, expected=not future, unsupported=not future and year < 2018,
                note="The project has no systematic tyre-compound source before FastF1 timing coverage (2018 onward)." if year < 2018 else None,
            ),
            "weather_observations": _cell(weather, expected=not future),
            "race_results": _cell(int(row.get("result_rows") or 0), expected=not future,
                                  note="Race-result records are not stored for this event." if not int(row.get("result_rows") or 0) else None),
            "qualifying_results": _cell(int(row.get("qualifying_rows") or 0), expected=not future,
                                         note="Qualifying results are not stored for this event." if not int(row.get("qualifying_rows") or 0) else None),
        }
        if future:
            event["overall_status"] = "not_applicable"
            for key in ("event_entries", "race_laps", "pit_stops", "tyre_compounds", "weather_observations"):
                event[key]["note"] = event[key]["note"] or "No completed-event observations expected yet."
        else:
            statuses = [event[key]["status"] for key in ("event_entries", "race_laps", "pit_stops", "tyre_compounds", "weather_observations")]
            available_count = sum(status == "available" for status in statuses)
            event["overall_status"] = "unavailable" if available_count == 0 else "available" if available_count == len(statuses) else "partial"
        event_results.append(event)

    dimensions = ("calendar", "event_entries", "race_laps", "pit_stops", "tyre_compounds", "weather_observations", "race_results", "qualifying_results")
    summary = {}
    for dimension in dimensions:
        counts: dict[str, int] = {}
        records = 0
        for event in event_results:
            cell = event[dimension]
            counts[cell["status"]] = counts.get(cell["status"], 0) + 1
            records += int(cell["records"])
        summary[dimension] = {"events_by_status": counts, "records": records}
    scheduled = len(event_results)
    expected_races = [event for event in event_results if event["overall_status"] != "not_applicable"]
    observed = sum(event["race_laps"]["records"] > 0 for event in expected_races)
    return {
        "season": int(season), "scheduled_races": scheduled, "races_with_observed_laps": int(observed),
        "races_expected_to_have_observations": len(expected_races),
        "races_missing_lap_observations": max(0, len(expected_races) - observed),
        "status_key": ["available", "partial", "unavailable", "provider_temporarily_unavailable", "historical_source_not_supported", "not_applicable"],
        "dimensions": summary, "events": event_results,
        "provider_health_note": "Provider availability is reported separately from stored-data coverage; an empty cell does not establish a provider outage.",
    }
