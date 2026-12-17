"""One-shot synchronization command for an external scheduler or local operator."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone

from services.database import initialize_schema
from services.ingestion.ledger import claim_sync_job, finish_ingestion, finish_sync_job, start_ingestion


def main() -> int:
    parser = argparse.ArgumentParser(description="Refresh calendars and newly completed race data once, outside the Flask request process.")
    parser.add_argument("--job-key", help="Deterministic idempotency key; defaults to one run per UTC date.")
    parser.add_argument("--backfill-circuit-history", action="store_true", help="Also fetch selected historical circuit samples; may make many provider requests.")
    parser.add_argument("--force", action="store_true", help="Use a unique key to run again even if today's default job succeeded.")
    args = parser.parse_args()
    initialize_schema()
    day = datetime.now(timezone.utc).date().isoformat()
    job_key = args.job_key or (f"sync-all:{day}:manual" if args.force else f"sync-all:{day}")
    if not claim_sync_job(job_key, "sync_all"):
        print(json.dumps({"job_key": job_key, "status": "SKIPPED", "reason": "Already completed or currently owned by another worker."}))
        return 0
    try:
        run_id = start_ingestion("FastF1 / Jolpica F1", "completed_race_sync")
        from startup_sync import run_startup_sync

        result = run_startup_sync()
        if args.backfill_circuit_history:
            from historical_import import update_historical_circuit_data

            result["historical_circuit_backfill"] = update_historical_circuit_data()
        status = str(result.get("sync_status") or "complete").casefold()
        job_status = "SUCCEEDED" if status == "complete" else "PARTIAL" if status == "partial" else "FAILED"
        finish_ingestion(
            run_id, status=job_status,
            records_retrieved=int(result.get("lap_rows_added", 0)),
            records_inserted=int(result.get("lap_rows_added", 0)),
            records_failed=sum(1 for row in result.get("race_status", []) if row.get("status") in {"unavailable", "schedule-missing", "no-usable-race-laps"}),
        )
        finish_sync_job(job_key, status=job_status, result=result)
        print(json.dumps({"job_key": job_key, "status": job_status, "result": result}, indent=2, ensure_ascii=False, default=str))
        return 0 if job_status != "FAILED" else 1
    except Exception as error:
        try:
            if "run_id" in locals():
                finish_ingestion(run_id, status="FAILED", error=error)
        except Exception:
            pass
        finish_sync_job(job_key, status="FAILED", error=error)
        print(json.dumps({"job_key": job_key, "status": "FAILED", "error": "Synchronization failed. Inspect the ingestion ledger for a safe error summary."}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
