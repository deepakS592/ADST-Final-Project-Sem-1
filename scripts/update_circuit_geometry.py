"""Fetch TIF1 public race telemetry and store validated GPS circuit geometry."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.circuit_intelligence import refresh_event_layout
from services.data_service import completed_events_for_season, seasons


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch public TIF1 race GPS geometry for completed events (2018+); no F1 TV authentication is used.")
    parser.add_argument("event_id", nargs="?", help="Event ID from the local race calendar")
    parser.add_argument("--season", type=int, help="Refresh every completed event with available FastF1 telemetry in a season")
    parser.add_argument("--all-completed", action="store_true", help="Refresh completed events from all seasons (2018+ only)")
    args = parser.parse_args()
    if args.event_id:
        try:
            results = [refresh_event_layout(args.event_id)]
        except Exception as error:
            results = [{"event_id": args.event_id, "status": "UNAVAILABLE", "reason": f"{type(error).__name__}: {str(error)[:300]}"}]
    elif args.season is not None or args.all_completed:
        years = [args.season] if args.season is not None else seasons()
        years = [year for year in years if int(year) >= 2018]
        targets = [event for year in years for event in completed_events_for_season(year)]
        targets = [event for event in targets if int(event.get("season") or 0) >= 2018]
        results = []
        for index, event in enumerate(targets, start=1):
            print(f"[{index}/{len(targets)}] {event.get('race')} ({event.get('season')})", flush=True)
            try:
                results.append(refresh_event_layout(str(event["event_id"])))
            except Exception as error:
                results.append({"event_id": event.get("event_id"), "status": "UNAVAILABLE", "reason": str(error)[:300]})
    else:
        parser.error("Provide an event_id, --season YEAR, or --all-completed.")
    stored = sum(row.get("status") == "SESSION_TRACE_STORED" for row in results)
    preserved = sum(row.get("status") == "EXISTING_LAYOUT_PRESERVED" for row in results)
    unavailable = [row for row in results if row.get("status") == "UNAVAILABLE"]
    print(f"Summary: {stored} layouts stored, {preserved} valid existing layouts preserved, {len(unavailable)} unavailable.")
    if unavailable:
        print("Unavailable events: " + ", ".join(str(row.get("event_id")) for row in unavailable))
    print(json.dumps(results, indent=2, ensure_ascii=False, default=str))
    return 0 if results and (stored or preserved) else 1


if __name__ == "__main__":
    raise SystemExit(main())
