"""Resumable event-level historical import from Jolpica's Ergast-compatible API.

This module stores only fields returned by the source. Absent tyre, weather, or
telemetry values remain absent; they are never synthesized into observations.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from jolpica_f1 import JolpicaError, JolpicaF1Client, circuit_fields, race_date
from services.data_service import _event_id
from services.database import connect, initialize_schema
from services.ingestion.ledger import finish_ingestion, start_ingestion

SOURCE = "Jolpica F1"


def _text(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _int(value: Any) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _float(value: Any) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _upsert_driver(connection, raw: dict[str, Any], now: str) -> str | None:
    driver_id = _text(raw.get("driverId"))
    given, family = _text(raw.get("givenName")), _text(raw.get("familyName"))
    if not driver_id or not given or not family:
        return None
    connection.execute(
        "INSERT INTO drivers(driver_id,code,number,given_name,family_name,date_of_birth,nationality,source,updated_at_utc) "
        "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(driver_id) DO UPDATE SET code=excluded.code,number=excluded.number,"
        "given_name=excluded.given_name,family_name=excluded.family_name,date_of_birth=excluded.date_of_birth,"
        "nationality=excluded.nationality,source=excluded.source,updated_at_utc=excluded.updated_at_utc",
        (driver_id, _text(raw.get("code")), _text(raw.get("permanentNumber")), given, family,
         _text(raw.get("dateOfBirth")), _text(raw.get("nationality")), SOURCE, now),
    )
    aliases = (
        (driver_id, "provider_id"), (_text(raw.get("code")), "code"),
        (_text(raw.get("permanentNumber")), "permanent_number"),
        (" ".join((given, family)), "full_name"),
        (" ".join((family, given)), "reversed_name"),
    )
    for alias, alias_type in aliases:
        if alias:
            connection.execute(
                "INSERT INTO driver_aliases(driver_id,alias,alias_type,source) VALUES(?,?,?,?) ON CONFLICT(driver_id,alias,alias_type) DO NOTHING",
                (driver_id, alias, alias_type, SOURCE),
            )
    return driver_id


def _upsert_constructor(connection, raw: dict[str, Any], now: str) -> str | None:
    constructor_id, name = _text(raw.get("constructorId")), _text(raw.get("name"))
    if not constructor_id or not name:
        return None
    connection.execute(
        "INSERT INTO constructors(constructor_id,name,nationality,source,updated_at_utc) VALUES(?,?,?,?,?) "
        "ON CONFLICT(constructor_id) DO UPDATE SET name=excluded.name,nationality=excluded.nationality,"
        "source=excluded.source,updated_at_utc=excluded.updated_at_utc",
        (constructor_id, name, _text(raw.get("nationality")), SOURCE, now),
    )
    return constructor_id


def _store_event(connection, raw: dict[str, Any], season: int, round_number: int, now: str) -> str:
    name = _text(raw.get("raceName")) or f"Round {round_number}"
    circuit, country, location = circuit_fields(raw)
    day = race_date(raw)
    event_id = None
    if day and circuit:
        existing = connection.execute(
            "SELECT event_id FROM events WHERE season=? AND round=? AND event_date=? AND LOWER(TRIM(circuit))=LOWER(TRIM(?)) ORDER BY event_id LIMIT 1",
            (season, round_number, day.isoformat(), circuit),
        ).fetchone()
        if existing:
            event_id = str(existing[0])
    event_id = event_id or _event_id(season, round_number, name)
    connection.execute(
        "INSERT INTO events(event_id,season,round,race,event_name,official_event_name,circuit,country,location,event_date,season_status) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(event_id) DO UPDATE SET "
        "event_name=COALESCE(excluded.event_name,events.event_name),official_event_name=COALESCE(excluded.official_event_name,events.official_event_name),"
        "circuit=COALESCE(excluded.circuit,events.circuit),country=COALESCE(excluded.country,events.country),"
        "location=COALESCE(excluded.location,events.location),event_date=COALESCE(excluded.event_date,events.event_date)",
        (event_id, season, round_number, name, name, name, circuit or None, country or None, location or None,
         day.isoformat() if day else None, "historical" if day and day < date.today() else "upcoming"),
    )
    connection.execute(
        "INSERT INTO event_aliases(event_id,provider,provider_event_id,alias,event_type,source) "
        "VALUES(?,?,?,?,?,?) ON CONFLICT(event_id,provider,alias,event_type) DO NOTHING",
        (event_id, SOURCE, f"{season}:{round_number}", name, "GRAND_PRIX", SOURCE),
    )
    return event_id


def _store_results(connection, event_id: str, season: int, results: list[dict[str, Any]], now: str) -> int:
    count = 0
    for row in results:
        driver_id = _upsert_driver(connection, row.get("Driver") or {}, now)
        constructors = row.get("Constructor") or []
        constructor_id = _upsert_constructor(connection, constructors[0], now) if constructors else None
        if not driver_id:
            continue
        time_row, fastest = row.get("Time") or {}, row.get("FastestLap") or {}
        fastest_time = fastest.get("Time") or {}
        connection.execute(
            "INSERT INTO race_results(event_id,driver_id,constructor_id,grid,position,position_text,points,laps,status,time_text,time_millis,fastest_lap,fastest_lap_rank,fastest_lap_time,source) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(event_id,driver_id) DO UPDATE SET "
            "constructor_id=excluded.constructor_id,grid=excluded.grid,position=excluded.position,position_text=excluded.position_text,"
            "points=excluded.points,laps=excluded.laps,status=excluded.status,time_text=excluded.time_text,time_millis=excluded.time_millis,"
            "fastest_lap=excluded.fastest_lap,fastest_lap_rank=excluded.fastest_lap_rank,fastest_lap_time=excluded.fastest_lap_time,source=excluded.source",
            (event_id, driver_id, constructor_id, _int(row.get("grid")), _int(row.get("position")),
             _text(row.get("positionText")), _float(row.get("points")), _int(row.get("laps")), _text(row.get("status")),
             _text(time_row.get("time")), _int(time_row.get("millis")), _int(fastest.get("lap")),
             _int(fastest.get("rank")), _text(fastest_time.get("time")), SOURCE),
        )
        if constructor_id:
            connection.execute(
                "INSERT INTO season_driver_roster(season,driver_id,constructor_id,source) VALUES(?,?,?,?) "
                "ON CONFLICT(season,driver_id,constructor_id) DO UPDATE SET source=excluded.source",
                (season, driver_id, constructor_id, SOURCE),
            )
        code = _text((row.get("Driver") or {}).get("code")) or driver_id.upper()[:3]
        driver_name = " ".join(part for part in (_text((row.get("Driver") or {}).get("givenName")), _text((row.get("Driver") or {}).get("familyName"))) if part)
        team = _text(constructors[0].get("name")) if constructors else None
        connection.execute(
            "INSERT INTO event_drivers(event_id,driver_code,driver_name,driver_number,team) VALUES(?,?,?,?,?) "
            "ON CONFLICT(event_id,driver_code) DO UPDATE SET driver_name=excluded.driver_name,driver_number=excluded.driver_number,team=excluded.team",
            (event_id, code, driver_name, _text((row.get("Driver") or {}).get("permanentNumber")), team),
        )
        count += 1
    return count


def _store_qualifying(connection, event_id: str, rows: list[dict[str, Any]], now: str) -> int:
    count = 0
    for row in rows:
        driver_id = _upsert_driver(connection, row.get("Driver") or {}, now)
        constructors = row.get("Constructor") or []
        constructor_id = _upsert_constructor(connection, constructors[0], now) if constructors else None
        if not driver_id:
            continue
        connection.execute(
            "INSERT INTO qualifying_results(event_id,driver_id,constructor_id,position,q1,q2,q3,source) VALUES(?,?,?,?,?,?,?,?) "
            "ON CONFLICT(event_id,driver_id) DO UPDATE SET constructor_id=excluded.constructor_id,position=excluded.position,q1=excluded.q1,q2=excluded.q2,q3=excluded.q3,source=excluded.source",
            (event_id, driver_id, constructor_id, _int(row.get("position")), _text(row.get("Q1")), _text(row.get("Q2")), _text(row.get("Q3")), SOURCE),
        )
        count += 1
    return count


def import_historical_event(season: int, round_number: int, *, client: JolpicaF1Client) -> dict[str, Any]:
    """Fetch and idempotently store one event; provider failures are resumable."""
    initialize_schema()
    run_id = start_ingestion(SOURCE, "historical_event", season=season, event_id=f"{season}:{round_number}")
    retrieved = inserted = failed = 0
    missing: list[str] = []
    try:
        metadata, results = client.fetch_results(season, round_number)
        if not metadata:
            raise JolpicaError(f"No race result event found for {season} round {round_number}.")
        if not results:
            raise JolpicaError(f"No race classification rows are available for {season} round {round_number}.")
        retrieved += len(results)
        _, qualifying = client.fetch_qualifying(season, round_number)
        retrieved += len(qualifying)
        if not qualifying:
            missing.append("qualifying")
        try:
            driver_standings = client.fetch_driver_standings(season, round_number)
            constructor_standings = client.fetch_constructor_standings(season, round_number)
            retrieved += len(driver_standings) + len(constructor_standings)
        except JolpicaError:
            driver_standings, constructor_standings = [], []
            missing.append("championship standings")
        if season >= 1996:
            lap_meta, laps = client.fetch_laps(season, round_number)
            retrieved += len(laps)
            if not laps:
                missing.append("laps")
        else:
            lap_meta, laps = None, []
            missing.append("laps (outside endpoint coverage)")
        if season >= 2011:
            pit_rows = client.fetch_pit_stops(season, round_number)
            retrieved += len(pit_rows)
            if not pit_rows:
                missing.append("pit stops")
        else:
            pit_rows = []
            missing.append("pit stops (source coverage begins later)")

        now = datetime.now(timezone.utc).isoformat()
        with connect() as connection:
            event_id = _store_event(connection, metadata, season, round_number, now)
            inserted += _store_results(connection, event_id, season, results, now)
            inserted += _store_qualifying(connection, event_id, qualifying, now)
            for row in driver_standings:
                driver_id = _upsert_driver(connection, row.get("Driver") or {}, now)
                if driver_id:
                    connection.execute(
                        "INSERT INTO driver_standings(season,round,driver_id,position,points,wins,source) VALUES(?,?,?,?,?,?,?) "
                        "ON CONFLICT(season,round,driver_id) DO UPDATE SET position=excluded.position,points=excluded.points,wins=excluded.wins,source=excluded.source",
                        (season, round_number, driver_id, _int(row.get("position")), _float(row.get("points")), _int(row.get("wins")), SOURCE),
                    )
                    inserted += 1
            for row in constructor_standings:
                constructor = _upsert_constructor(connection, row.get("Constructor") or {}, now)
                if constructor:
                    connection.execute(
                        "INSERT INTO constructor_standings(season,round,constructor_id,position,points,wins,source) VALUES(?,?,?,?,?,?,?) "
                        "ON CONFLICT(season,round,constructor_id) DO UPDATE SET position=excluded.position,points=excluded.points,wins=excluded.wins,source=excluded.source",
                        (season, round_number, constructor, _int(row.get("position")), _float(row.get("points")), _int(row.get("wins")), SOURCE),
                    )
                    inserted += 1
            for row in laps:
                driver = _text(row.get("driver"))
                lap = _int(row.get("lap_number"))
                if not driver or not lap:
                    continue
                connection.execute(
                    "INSERT INTO lap_observations(event_id,driver_id,lap_number,position,lap_time,source) VALUES(?,?,?,?,?,?) "
                    "ON CONFLICT(event_id,driver_id,lap_number) DO UPDATE SET position=excluded.position,lap_time=excluded.lap_time,source=excluded.source",
                    (event_id, driver, lap, _int(row.get("position")), _text(row.get("lap_time")), SOURCE),
                )
            inserted += len(laps)
            for row in pit_rows:
                driver = _text(row.get("driver")); stop = _int(row.get("stop_number")); lap = _int(row.get("pit_lap"))
                if not driver or lap is None:
                    continue
                stop = stop or (lap * 1000 + 1)
                connection.execute(
                    "INSERT INTO pit_stops(event_id,driver_id,stop_number,lap,time_text,duration_seconds,source) VALUES(?,?,?,?,?,?,?) "
                    "ON CONFLICT(event_id,driver_id,stop_number) DO UPDATE SET lap=excluded.lap,time_text=excluded.time_text,duration_seconds=excluded.duration_seconds,source=excluded.source",
                    (event_id, driver, stop, lap, None, _float(row.get("duration_seconds")), SOURCE),
                )
            # Missing optional details never replace existing valid rows.
        finish_ingestion(run_id, status="PARTIAL" if missing else "SUCCEEDED", records_retrieved=retrieved,
                         records_inserted=inserted, records_failed=len(missing), retry_count=getattr(client, "retry_count", 0))
        evaluated = {"evaluated": 0, "skipped": 0}
        try:
            from services.analytics.prediction_accuracy import evaluate_event_predictions
            evaluated = evaluate_event_predictions(event_id)
        except Exception:
            # Import durability takes precedence over the optional analytics pass.
            pass
        return {"event_id": event_id, "season": season, "round": round_number, "status": "PARTIAL" if missing else "SUCCEEDED",
                "results": len(results), "qualifying": len(qualifying), "laps": len(laps), "pit_stops": len(pit_rows),
                "driver_standings": len(driver_standings), "constructor_standings": len(constructor_standings),
                "prediction_evaluations": evaluated, "missing": missing}
    except Exception as error:
        finish_ingestion(run_id, status="FAILED", records_retrieved=retrieved, records_inserted=inserted,
                         records_failed=max(1, failed), retry_count=getattr(client, "retry_count", 0), error=error)
        raise


def backfill_historical(*, start_year: int = 2006, end_year: int | None = None,
                        season: int | None = None, event: int | None = None,
                        dry_run: bool = False, resume: bool = True, limit: int | None = None,
                        client: JolpicaF1Client | None = None) -> dict[str, Any]:
    initialize_schema()
    api = client or JolpicaF1Client()
    current = date.today().year
    end = min(int(end_year or current), current)
    years = [int(season)] if season is not None else list(range(max(1950, int(start_year)), end + 1))
    plan: list[tuple[int, int, dict[str, Any]]] = []
    for year in years:
        if year < 1950 or year > current:
            continue
        schedule = api.fetch_schedule(year)
        for item in schedule:
            round_number = _int(item.get("round"))
            if round_number is None or (event is not None and round_number != int(event)):
                continue
            scheduled_day = race_date(item)
            if scheduled_day is not None and scheduled_day >= date.today():
                continue
            plan.append((year, round_number, item))
    if limit is not None:
        plan = plan[:max(0, int(limit))]
    if dry_run:
        return {"dry_run": True, "planned_events": len(plan), "seasons": years,
                "events": [{"season": year, "round": rnd, "race": row.get("raceName")} for year, rnd, row in plan]}
    reports = []
    for year, round_number, _row in plan:
        if resume:
            with connect() as connection:
                completed = connection.execute(
                    "SELECT 1 FROM ingestion_runs WHERE provider=? AND data_type='historical_event' AND season=? AND event_id=? AND status='SUCCEEDED' ORDER BY id DESC LIMIT 1",
                    (SOURCE, year, f"{year}:{round_number}"),
                ).fetchone()
            if completed:
                reports.append({"season": year, "round": round_number, "status": "SKIPPED_ALREADY_IMPORTED"})
                continue
        try:
            reports.append(import_historical_event(year, round_number, client=api))
        except Exception as error:
            reports.append({"season": year, "round": round_number, "status": "FAILED", "error": str(error)[:300]})
    return {"dry_run": False, "planned_events": len(plan), "processed_events": len(reports),
            "succeeded": sum(row.get("status") == "SUCCEEDED" for row in reports),
            "partial": sum(row.get("status") == "PARTIAL" for row in reports),
            "failed": sum(row.get("status") == "FAILED" for row in reports), "events": reports}


def historical_coverage() -> list[dict[str, Any]]:
    initialize_schema()
    with connect() as connection:
        years = [int(row[0]) for row in connection.execute("SELECT DISTINCT season FROM events ORDER BY season")]
        return [{"season": year, **{
            name: int(connection.execute(query, (year,)).fetchone()[0])
            for name, query in {
                "events": "SELECT COUNT(*) FROM events WHERE season=?",
                "results_events": "SELECT COUNT(DISTINCT e.event_id) FROM events e JOIN race_results r ON r.event_id=e.event_id WHERE e.season=?",
                "qualifying_events": "SELECT COUNT(DISTINCT e.event_id) FROM events e JOIN qualifying_results q ON q.event_id=e.event_id WHERE e.season=?",
                "lap_events": "SELECT COUNT(DISTINCT e.event_id) FROM events e JOIN lap_observations l ON l.event_id=e.event_id WHERE e.season=?",
                "pit_stop_events": "SELECT COUNT(DISTINCT e.event_id) FROM events e JOIN pit_stops p ON p.event_id=e.event_id WHERE e.season=?",
                "driver_standings_events": "SELECT COUNT(DISTINCT e.event_id) FROM events e JOIN driver_standings s ON s.season=e.season AND s.round=e.round WHERE e.season=?",
                "constructor_standings_events": "SELECT COUNT(DISTINCT e.event_id) FROM events e JOIN constructor_standings s ON s.season=e.season AND s.round=e.round WHERE e.season=?",
                "weather_events": "SELECT COUNT(DISTINCT e.event_id) FROM events e JOIN weather_observations w ON w.event_id=e.event_id WHERE e.season=?",
                "tyre_observation_events": "SELECT COUNT(DISTINCT event_id) FROM laps WHERE Season=? AND UPPER(Compound) IN ('SOFT','MEDIUM','HARD','INTERMEDIATE','WET')",
            }.items()
        }} for year in years]
