"""Repair the local F1 calendar and missing completed-race observations.

This is an operator-run command, not a Flask startup task. It imports calendar
metadata for the full championship archive, then uses the existing FastF1
sync path to fetch missing completed races for the current and next season.
Optionally, --maps fetches real GPS track traces for completed events from 2018+.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import CALENDAR_UPDATES_PATH
from jolpica_f1 import JolpicaF1Client
from calendar_import import _jolpica_rows
from services.database import initialize_schema
from services.data_service import sync_calendar_metadata, events_for_season, completed_events_for_season


def backfill_calendars(start_year: int, end_year: int) -> dict:
    client = JolpicaF1Client()
    existing = pd.DataFrame()
    if CALENDAR_UPDATES_PATH.exists():
        try:
            existing = pd.read_csv(CALENDAR_UPDATES_PATH, low_memory=False)
        except Exception:
            existing = pd.DataFrame()
    by_key = {}
    if not existing.empty and {"Season", "Round"}.issubset(existing.columns):
        for row in existing.to_dict("records"):
            try:
                by_key[(int(row["Season"]), int(row["Round"]))] = row
            except (TypeError, ValueError):
                continue
    refreshed, failures = [], []
    for year in range(start_year, end_year + 1):
        try:
            rows = _jolpica_rows(year, client)
            if rows:
                for row in rows:
                    by_key[(int(row["Season"]), int(row["Round"]))] = row
                refreshed.append(year)
            else:
                failures.append({"season": year, "reason": "No race calendar rows returned"})
        except Exception as error:
            failures.append({"season": year, "reason": str(error)[:240]})
        if year % 10 == 0 or year == end_year:
            print(f"Calendar import progress: {year}/{end_year} · {len(refreshed)} seasons", flush=True)
    frame = pd.DataFrame(by_key.values())
    if not frame.empty:
        frame = frame.sort_values(["Season", "Round"]).reset_index(drop=True)
    CALENDAR_UPDATES_PATH.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(CALENDAR_UPDATES_PATH, index=False, encoding="utf-8")
    inserted = sync_calendar_metadata(refreshed_seasons=refreshed)
    return {"seasons_refreshed": len(refreshed), "calendar_rows": len(frame), "events_inserted": inserted,
            "failed_seasons": failures, "provider_requests": client.requests_made}


def backfill_maps(start_year: int, end_year: int) -> dict:
    from services.circuit_intelligence import event_layout, refresh_event_layout
    outcomes = []
    for year in range(max(2018, start_year), end_year + 1):
        targets = completed_events_for_season(year)
        for index, event in enumerate(targets, start=1):
            if event_layout(str(event["event_id"])):
                continue
            try:
                result = refresh_event_layout(str(event["event_id"]))
            except Exception as error:
                result = {"event_id": event["event_id"], "status": "UNAVAILABLE", "reason": str(error)[:240]}
            outcomes.append(result)
        print(f"Map refresh: {year} · {len(targets)} completed events checked", flush=True)
    return {"checked": len(outcomes), "stored": sum(row.get("status") == "SESSION_TRACE_STORED" for row in outcomes),
            "unavailable": sum(row.get("status") != "SESSION_TRACE_STORED" for row in outcomes)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Repair full-season F1 calendars and missing completed-race data locally.")
    parser.add_argument("--start-year", type=int, default=1950)
    parser.add_argument("--end-year", type=int, default=None, help="Defaults to current year + 1")
    parser.add_argument("--skip-race-sync", action="store_true", help="Only import full historical calendar metadata")
    parser.add_argument("--maps", action="store_true", help="Fetch actual FastF1 GPS maps for completed races (many requests)")
    args = parser.parse_args()
    from services.data_service import app_today
    end_year = args.end_year or app_today().year + 1
    if args.start_year < 1950 or end_year < args.start_year:
        parser.error("Use a start year >=1950 and an end year >= start year.")
    initialize_schema()
    report = {"calendar": backfill_calendars(args.start_year, end_year)}
    if not args.skip_race_sync:
        print("Refreshing missing completed race-lap observations and future prediction bundles…", flush=True)
        from startup_sync import run_startup_sync
        report["race_sync"] = run_startup_sync()
    if args.maps:
        print("Fetching verified FastF1 circuit GPS traces…", flush=True)
        report["maps"] = backfill_maps(args.start_year, end_year)
    print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
