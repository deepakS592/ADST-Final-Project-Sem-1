"""Run a bounded, resumable Jolpica historical data backfill."""
from __future__ import annotations

import argparse
import json

from services.historical_ingestion import backfill_historical, historical_coverage


def main() -> int:
    parser = argparse.ArgumentParser(description="Import historical Jolpica results, qualifying, laps and pit stops.")
    parser.add_argument("--start-year", type=int, default=2006)
    parser.add_argument("--end-year", type=str, default="LATEST", help="Season year or LATEST")
    parser.add_argument("--season", type=int)
    parser.add_argument("--event", type=int, help="Round number within the selected season(s)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--resume", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--limit", type=int, help="Maximum events processed (useful for safe trial runs)")
    parser.add_argument("--coverage", action="store_true", help="Print populated local season/field coverage")
    args = parser.parse_args()
    if args.coverage:
        print(json.dumps(historical_coverage(), indent=2))
        return 0
    end = None if str(args.end_year).upper() == "LATEST" else int(args.end_year)
    result = backfill_historical(start_year=args.start_year, end_year=end, season=args.season,
                                 event=args.event, dry_run=args.dry_run, resume=args.resume, limit=args.limit)
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    return 1 if result.get("failed") else 0


if __name__ == "__main__":
    raise SystemExit(main())
