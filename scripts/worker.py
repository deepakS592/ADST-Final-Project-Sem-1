"""One-shot external scheduler entry point; never starts inside Gunicorn."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone

from services.database import initialize_schema
from services.ingestion.ledger import claim_sync_job, finish_sync_job


def _inner_sync_payload(stdout: str) -> dict | None:
    """Find the sync-all JSON summary, allowing harmless log lines around it."""
    for line in reversed((stdout or "").splitlines()):
        try:
            value = json.loads(line)
        except (TypeError, json.JSONDecodeError):
            continue
        if isinstance(value, dict) and isinstance(value.get("status"), str):
            return value
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Run one idempotent scheduled F1 data or evaluation job.")
    parser.add_argument("job", choices=("sync", "backfill", "weather", "circuit", "evaluate", "train"))
    parser.add_argument("--event-id", help="Required for weather/circuit refresh or cutoff bundle training")
    parser.add_argument("--season", type=int, help="Optional bounded season for historical backfill")
    parser.add_argument("--force", action="store_true", help="Use a unique run key instead of the daily idempotency key")
    args = parser.parse_args()
    if args.job in {"weather", "circuit"} and not args.event_id:
        parser.error(f"{args.job} jobs require --event-id")
    initialize_schema()
    day = datetime.now(timezone.utc).date().isoformat()
    suffix = f":{datetime.now(timezone.utc).strftime('%H%M%S%f')}" if args.force else ""
    key = f"scheduled:{args.job}:{args.season or args.event_id or day}:{day}{suffix}"
    if not claim_sync_job(key, f"scheduled_{args.job}"):
        print(json.dumps({"job_key": key, "status": "SKIPPED"}))
        return 0
    commands = {
        "sync": ["-m", "scripts.sync_all"],
        "backfill": ["-m", "scripts.backfill_historical", "--season", str(args.season)] if args.season else ["-m", "scripts.backfill_historical", "--start-year", "2006", "--end-year", "LATEST", "--limit", "5"],
        "weather": ["-m", "scripts.update_weather", args.event_id],
        "circuit": ["-m", "scripts.update_circuit_geometry", args.event_id],
        "evaluate": ["-m", "scripts.evaluate_predictions"],
        "train": ["scripts/train_model.py", "--asof-event", args.event_id] if args.event_id else ["scripts/train_model.py", "--asof-upcoming"],
    }
    try:
        completed = subprocess.run([sys.executable, *commands[args.job]], check=False, capture_output=True, text=True)
        inner = _inner_sync_payload(completed.stdout) if args.job == "sync" else None
        if completed.returncode != 0:
            status = "FAILED"
        elif args.job == "sync":
            # sync-all deliberately returns zero for PARTIAL. Its explicit summary
            # is authoritative; missing or unrecognized status cannot imply success.
            status = {"succeeded": "SUCCEEDED", "partial": "PARTIAL", "failed": "FAILED"}.get(
                str((inner or {}).get("status") or "").casefold(), "PARTIAL"
            )
        else:
            status = "SUCCEEDED"
        result = {"command": commands[args.job], "returncode": completed.returncode,
                  "stdout_tail": completed.stdout[-3000:], "stderr_tail": completed.stderr[-3000:]}
        if inner is not None:
            result["inner_sync"] = inner
        detail = None
        if status == "FAILED":
            detail = (completed.stderr or completed.stdout or "Scheduled command returned a failure.")[-3000:]
        elif status == "PARTIAL":
            detail = str((inner or {}).get("error") or (inner or {}).get("reason") or
                         "Inner synchronization reported partial completion or omitted its status summary.")
        finish_sync_job(key, status=status, result=result, error=detail)
        print(json.dumps({"job_key": key, "status": status, **result}, indent=2, ensure_ascii=False))
        return 1 if status == "FAILED" else 0
    except Exception as error:
        finish_sync_job(key, status="FAILED", error=error)
        print(json.dumps({"job_key": key, "status": "FAILED", "error": str(error)[:300]}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
