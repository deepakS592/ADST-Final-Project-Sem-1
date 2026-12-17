"""Small SQLite-backed model catalogue with explicit promotion safeguards."""
from __future__ import annotations

import hashlib
import json
import platform
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import sklearn

from services.database import connect, initialize_schema


def register_artifact(*, model_name: str, version: str, artifact_path: str | Path,
                      metrics: dict[str, Any] | None = None, feature_schema: list[str] | None = None,
                      training_window: str | None = None, data_fingerprint: str | None = None,
                      approval_status: str = "CANDIDATE") -> dict[str, Any]:
    path = Path(artifact_path)
    if not path.is_file():
        raise FileNotFoundError(f"Model artifact does not exist: {path}")
    checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    initialize_schema()
    model_id = f"{model_name}:{version}:{checksum[:12]}"
    with connect() as connection:
        connection.execute(
            "INSERT INTO model_registry(model_id,model_name,version,created_at_utc,training_window,data_fingerprint,feature_schema_json,python_version,sklearn_version,metrics_json,artifact_path,artifact_sha256,approval_status) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(model_id) DO UPDATE SET metrics_json=excluded.metrics_json,artifact_path=excluded.artifact_path,artifact_sha256=excluded.artifact_sha256",
            (model_id, model_name, version, datetime.now(timezone.utc).isoformat(), training_window, data_fingerprint,
             json.dumps(feature_schema or []), platform.python_version(), sklearn.__version__,
             json.dumps(metrics or {}, sort_keys=True), str(path.resolve()), checksum, approval_status.upper()),
        )
    return {"model_id": model_id, "model_name": model_name, "version": version, "artifact_sha256": checksum,
            "approval_status": approval_status.upper(), "artifact_path": str(path.resolve())}


def model_history(*, model_name: str | None = None) -> list[dict[str, Any]]:
    initialize_schema()
    with connect() as connection:
        query = "SELECT * FROM model_registry"
        params: tuple = ()
        if model_name:
            query += " WHERE model_name=?"; params = (model_name,)
        query += " ORDER BY created_at_utc DESC"
        rows = [dict(row) for row in connection.execute(query, params)]
    for row in rows:
        for source, target in (("metrics_json", "metrics"), ("feature_schema_json", "feature_schema")):
            try: row[target] = json.loads(row.pop(source) or "{}")
            except (TypeError, json.JSONDecodeError): row[target] = {}
    return rows


def find_registered_artifact(artifact_path: str | Path, *, data_fingerprint: str | None = None,
                             feature_schema: list[str] | None = None) -> dict[str, Any] | None:
    """Return validated registry metadata for an exact artifact; detect tampering/staleness."""
    path = Path(artifact_path).resolve()
    if not path.is_file():
        raise ValueError("Registered model artifact is missing from disk.")
    initialize_schema()
    with connect() as connection:
        rows = connection.execute("SELECT * FROM model_registry WHERE artifact_path=? ORDER BY created_at_utc DESC", (str(path),)).fetchall()
    if not rows:
        return None  # legacy bundles remain compatible until explicitly registered
    checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    for raw in rows:
        row = dict(raw)
        if row.get("artifact_sha256") != checksum:
            continue
        stored_schema = json.loads(row.get("feature_schema_json") or "[]")
        if data_fingerprint and row.get("data_fingerprint") != data_fingerprint:
            continue
        if feature_schema is not None and stored_schema != feature_schema:
            continue
        row["feature_schema"] = stored_schema
        row["metrics"] = json.loads(row.get("metrics_json") or "{}")
        return row
    raise ValueError("Registered model artifact checksum, feature schema or data fingerprint does not match.")


def promote_model(model_id: str, *, metric: str, direction: str = "lower", minimum_improvement: float = 0.0) -> dict[str, Any]:
    """Promote only if candidate has a measured metric and is not worse than champion."""
    if direction not in {"lower", "higher"}:
        raise ValueError("Metric direction must be lower or higher.")
    initialize_schema()
    with connect() as connection:
        candidate = connection.execute("SELECT * FROM model_registry WHERE model_id=?", (model_id,)).fetchone()
        if candidate is None:
            raise ValueError("Unknown candidate model.")
        try: candidate_metrics = json.loads(candidate["metrics_json"] or "{}")
        except (TypeError, json.JSONDecodeError): candidate_metrics = {}
        if candidate_metrics.get("evaluation_status") != "TEMPORAL_VALIDATED" or int(candidate_metrics.get("evaluation_samples") or 0) < 1:
            raise ValueError("Promotion requires a completed temporal evaluation with at least one held-out sample.")
        if candidate["artifact_path"]:
            find_registered_artifact(candidate["artifact_path"], data_fingerprint=candidate["data_fingerprint"] or None)
        value = candidate_metrics.get(metric)
        if not isinstance(value, (int, float)):
            raise ValueError(f"Candidate has no numeric evaluation metric '{metric}'.")
        champion = connection.execute("SELECT * FROM model_registry WHERE model_name=? AND approval_status='CHAMPION'", (candidate["model_name"],)).fetchone()
        previous_id = champion["model_id"] if champion else None
        if champion:
            if (candidate["feature_schema_json"] or "[]") != (champion["feature_schema_json"] or "[]"):
                raise ValueError("Candidate feature schema differs from the current champion; promotion is blocked.")
            try: champion_value = json.loads(champion["metrics_json"] or "{}").get(metric)
            except (TypeError, json.JSONDecodeError): champion_value = None
            if not isinstance(champion_value, (int, float)):
                raise ValueError("The current champion lacks the selected comparison metric; promotion is blocked.")
            improvement = (champion_value - value) if direction == "lower" else (value - champion_value)
            if improvement < float(minimum_improvement):
                raise ValueError("Candidate did not meet the champion improvement threshold.")
            connection.execute("UPDATE model_registry SET approval_status='ROLLBACK_AVAILABLE',rollback_to_model_id=NULL WHERE model_id=?", (previous_id,))
        connection.execute("UPDATE model_registry SET approval_status='CHAMPION',promoted_at_utc=?,rollback_to_model_id=? WHERE model_id=?",
                           (datetime.now(timezone.utc).isoformat(), previous_id, model_id))
        return {"model_id": model_id, "previous_champion": previous_id, "metric": metric, "value": value, "status": "CHAMPION"}


def rollback_model(model_id: str) -> dict[str, Any]:
    initialize_schema()
    with connect() as connection:
        target = connection.execute("SELECT model_name,approval_status FROM model_registry WHERE model_id=?", (model_id,)).fetchone()
        if target is None or target["approval_status"] != "ROLLBACK_AVAILABLE":
            raise ValueError("Model is not an eligible rollback target.")
        connection.execute("UPDATE model_registry SET approval_status='ROLLBACK_AVAILABLE' WHERE model_name=? AND approval_status='CHAMPION'", (target["model_name"],))
        connection.execute("UPDATE model_registry SET approval_status='CHAMPION',promoted_at_utc=? WHERE model_id=?",
                           (datetime.now(timezone.utc).isoformat(), model_id))
    return {"model_id": model_id, "status": "CHAMPION"}
