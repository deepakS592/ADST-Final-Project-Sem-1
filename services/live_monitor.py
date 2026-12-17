"""Live-data availability contract; no historical values are exposed as live."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import os
import json


def live_status() -> dict:
    """Read an optional normalized external recorder snapshot and reject stale data."""
    snapshot_path = os.getenv("F1_LIVE_TIMING_SNAPSHOT", "").strip()
    retrieved = datetime.now(timezone.utc)
    base = {"provider": "FastF1 / F1 live timing recorder", "provider_configured": bool(snapshot_path),
            "retrieved_at_utc": retrieved.isoformat(), "snapshot_persistence": False}
    if not snapshot_path:
        return {**base, "status": "LIVE DATA UNAVAILABLE", "active_session": None, "freshness": None,
                "message": "No authenticated live recorder snapshot is configured. Historical session data is not shown as live timing."}
    try:
        path = Path(snapshot_path)
        if not path.is_file() or path.stat().st_size > 2_000_000:
            raise ValueError("snapshot missing or exceeds the 2 MB limit")
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        timestamp = datetime.fromisoformat(str(snapshot["timestamp_utc"]).replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            raise ValueError("snapshot timestamp must include a timezone")
        age_seconds = max(0, int((retrieved - timestamp.astimezone(timezone.utc)).total_seconds()))
        stale_after = max(10, min(600, int(os.getenv("F1_LIVE_STALE_SECONDS", "90"))))
        stale = age_seconds > stale_after
        return {**base, "status": "LIVE DATA STALE" if stale else "LIVE DATA AVAILABLE",
                "active_session": snapshot.get("session") if not stale else None,
                "session_status": snapshot.get("session_status") if not stale else None,
                "freshness": {"age_seconds": age_seconds, "stale_after_seconds": stale_after, "is_stale": stale},
                "timestamp_utc": timestamp.astimezone(timezone.utc).isoformat(),
                "race_control": snapshot.get("race_control", []) if not stale else [],
                "weather": snapshot.get("weather") if not stale else None,
                "drivers": snapshot.get("drivers", []) if not stale else [],
                "message": "Snapshot supplied by an independently authenticated recorder." if not stale else "The recorder snapshot is stale; live values are suppressed."}
    except Exception as error:
        return {**base, "status": "LIVE DATA UNAVAILABLE", "active_session": None, "freshness": None,
                "message": f"The configured recorder snapshot is invalid or unavailable ({str(error)[:160]})."}
