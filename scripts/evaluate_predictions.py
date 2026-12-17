"""Evaluate pending stored predictions against imported completed-event laps."""
from __future__ import annotations

import argparse
import json

from services.database import connect, initialize_schema
from services.analytics.prediction_accuracy import evaluate_event_predictions, prediction_accuracy_summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare predictions only to available completed-race observations.")
    parser.add_argument("--event", help="Evaluate one event ID; otherwise scan events with pending predictions")
    args = parser.parse_args()
    initialize_schema()
    if args.event:
        event_ids = [args.event]
    else:
        with connect() as connection:
            event_ids = [str(row[0]) for row in connection.execute(
                "SELECT DISTINCT event_id FROM predictions WHERE actual_outcome_available=0 ORDER BY event_id"
            )]
    results = [{"event_id": event_id, **evaluate_event_predictions(event_id)} for event_id in event_ids]
    print(json.dumps({"events_checked": len(event_ids), "results": results,
                      "summary": prediction_accuracy_summary()}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
