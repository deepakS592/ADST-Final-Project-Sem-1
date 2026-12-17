"""SQLite-backed ingestion ledger and single-run job lease helpers."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from services.database import connect, initialize_schema, is_postgres


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None = None) -> str:
    return (value or _now()).isoformat().replace("+00:00", "Z")


def start_ingestion(
    provider: str,
    data_type: str,
    *,
    season: int | None = None,
    event_id: str | None = None,
    retry_count: int = 0,
) -> int:
    """Create a running ingestion record before making external requests."""
    initialize_schema()
    with connect() as connection:
        cursor = connection.execute(
            "INSERT INTO ingestion_runs(provider,data_type,season,event_id,started_at_utc,retry_count,status) "
            "VALUES (?,?,?,?,?,?,?) RETURNING id",
            (str(provider), str(data_type), season, event_id, _iso(), max(0, int(retry_count)), "RUNNING"),
        )
        row = cursor.fetchone()
        return int(row[0])


def finish_ingestion(
    run_id: int,
    *,
    status: str,
    records_retrieved: int = 0,
    records_inserted: int = 0,
    records_updated: int = 0,
    records_failed: int = 0,
    retry_count: int | None = None,
    source_timestamp_utc: str | None = None,
    error: str | None = None,
) -> None:
    """Finalize a run without allowing error text to expose secrets or traces."""
    safe_status = str(status).upper()
    if safe_status not in {"SUCCEEDED", "PARTIAL", "FAILED"}:
        raise ValueError("Ingestion status must be SUCCEEDED, PARTIAL, or FAILED.")
    error_summary = " ".join(str(error or "").split())[:500] or None
    with connect() as connection:
        connection.execute(
            "UPDATE ingestion_runs SET finished_at_utc=?,source_timestamp_utc=?,records_retrieved=?,"
            "records_inserted=?,records_updated=?,records_failed=?,retry_count=COALESCE(?,retry_count),"
            "status=?,error_summary=? WHERE id=? AND status='RUNNING'",
            (_iso(), source_timestamp_utc, max(0, int(records_retrieved)), max(0, int(records_inserted)),
             max(0, int(records_updated)), max(0, int(records_failed)),
             None if retry_count is None else max(0, int(retry_count)), safe_status, error_summary, int(run_id)),
        )


def claim_sync_job(job_key: str, job_type: str, *, stale_after_minutes: int = 90) -> bool:
    """Claim a deterministic job key; completed jobs are idempotent, stale jobs recover."""
    initialize_schema()
    now = _now()
    now_text = _iso(now)
    stale_before = _iso(now - timedelta(minutes=max(1, int(stale_after_minutes))))
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if is_postgres():
            # SQLite's BEGIN IMMEDIATE serializes claims. PostgreSQL uses a
            # transaction-scoped advisory lock for the same deterministic key.
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (str(job_key),))
        row = connection.execute("SELECT status,started_at_utc,attempt_count FROM sync_jobs WHERE job_key=?", (job_key,)).fetchone()
        if row and row["status"] == "SUCCEEDED":
            return False
        if row and row["status"] == "RUNNING" and str(row["started_at_utc"]) >= stale_before:
            return False
        attempts = int(row["attempt_count"] or 0) + 1 if row else 1
        connection.execute(
            "INSERT INTO sync_jobs(job_key,job_type,status,attempt_count,created_at_utc,started_at_utc) "
            "VALUES (?,?, 'RUNNING',?,?,?) ON CONFLICT(job_key) DO UPDATE SET job_type=excluded.job_type,"
            "status='RUNNING',attempt_count=excluded.attempt_count,started_at_utc=excluded.started_at_utc,"
            "finished_at_utc=NULL,error_summary=NULL,result_json=NULL",
            (str(job_key), str(job_type), attempts, now_text, now_text),
        )
    return True


def finish_sync_job(job_key: str, *, status: str, result: dict[str, Any] | None = None, error: str | None = None) -> None:
    safe_status = str(status).upper()
    if safe_status not in {"SUCCEEDED", "PARTIAL", "FAILED"}:
        raise ValueError("Sync job status must be SUCCEEDED, PARTIAL, or FAILED.")
    encoded = json.dumps(result, ensure_ascii=False, default=str) if result is not None else None
    with connect() as connection:
        connection.execute(
            "UPDATE sync_jobs SET status=?,finished_at_utc=?,error_summary=?,result_json=? "
            "WHERE job_key=? AND status='RUNNING'",
            (safe_status, _iso(), " ".join(str(error or "").split())[:500] or None, encoded, str(job_key)),
        )


def ingestion_history(*, limit: int = 100) -> list[dict[str, Any]]:
    initialize_schema()
    size = min(500, max(1, int(limit)))
    with connect() as connection:
        return [dict(row) for row in connection.execute(
            "SELECT * FROM ingestion_runs ORDER BY id DESC LIMIT ?", (size,),
        )]


def sync_job_history(*, limit: int = 50) -> list[dict[str, Any]]:
    initialize_schema()
    size = min(250, max(1, int(limit)))
    with connect() as connection:
        rows = [dict(row) for row in connection.execute(
            "SELECT * FROM sync_jobs ORDER BY started_at_utc DESC LIMIT ?", (size,),
        )]
    for row in rows:
        try:
            row["result"] = json.loads(row.pop("result_json")) if row.get("result_json") else None
        except (TypeError, json.JSONDecodeError):
            row["result"] = None
    return rows


def provider_status() -> list[dict[str, Any]]:
    """Summarize last recorded ingestion outcomes without making live probes."""
    initialize_schema()
    with connect() as connection:
        return [dict(row) for row in connection.execute(
            "SELECT i.provider,i.status,i.started_at_utc,i.finished_at_utc,i.error_summary,i.data_type,"
            "i.records_retrieved,i.records_inserted,i.records_failed "
            "FROM ingestion_runs i JOIN (SELECT provider,MAX(id) AS latest_id FROM ingestion_runs GROUP BY provider) latest "
            "ON i.id=latest.latest_id ORDER BY i.provider"
        )]
