"""Safely reconcile archived child rows with final event aliases (SQLite only).

Dry-run is the default. Apply mode creates a SQLite online backup, changes only
canonical_event_id when exactly one extant legacy-import alias resolves the
archived old_event_id, and verifies row counts, JSON payloads and integrity.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from services.database import DATABASE_PATH, DATABASE_URL


def _payload_digest(conn: sqlite3.Connection) -> str:
    digest = hashlib.sha256()
    for row in conn.execute("SELECT archive_id,table_name,old_event_id,row_json FROM event_merge_archive ORDER BY archive_id"):
        digest.update(json.dumps(tuple(row), ensure_ascii=False, default=str).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def repair(database: Path, *, apply: bool = False, backup_path: Path | None = None) -> dict:
    database = database.resolve()
    if not database.is_file():
        raise FileNotFoundError(database)
    conn = sqlite3.connect(database)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"events", "event_aliases", "event_merge_archive"}.issubset(tables):
            raise RuntimeError("Required events, event_aliases and event_merge_archive tables must already exist.")
        total_before = conn.execute("SELECT COUNT(*) FROM event_merge_archive").fetchone()[0]
        digest_before = _payload_digest(conn)
        candidates, unresolved = [], []
        for row in conn.execute("SELECT archive_id,old_event_id,canonical_event_id FROM event_merge_archive ORDER BY archive_id"):
            targets = [str(r[0]) for r in conn.execute(
                "SELECT DISTINCT a.event_id FROM event_aliases a JOIN events e ON e.event_id=a.event_id "
                "WHERE a.provider='legacy-import' AND a.provider_event_id=?", (row["old_event_id"],)
            )]
            current_exists = conn.execute("SELECT 1 FROM events WHERE event_id=?", (row["canonical_event_id"],)).fetchone()
            if len(targets) == 1 and targets[0] != row["canonical_event_id"]:
                candidates.append({"archive_id": row["archive_id"], "old_event_id": row["old_event_id"],
                                   "from": row["canonical_event_id"], "to": targets[0],
                                   "current_target_exists": bool(current_exists)})
            elif len(targets) != 1:
                unresolved.append({"archive_id": row["archive_id"], "old_event_id": row["old_event_id"],
                                   "canonical_event_id": row["canonical_event_id"], "candidate_count": len(targets)})
        result = {"mode": "apply" if apply else "dry-run", "archive_rows": total_before,
                  "corrections": candidates, "unresolved_or_ambiguous": unresolved,
                  "row_json_sha256_before": digest_before}
        if not apply:
            return result
        backup_path = (backup_path or database.with_name(
            f"{database.stem}.pre-archive-reference-repair-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}{database.suffix}"
        )).resolve()
        if backup_path == database:
            raise ValueError("Backup path must differ from the database path.")
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        source = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
        target = sqlite3.connect(backup_path)
        try:
            source.backup(target)
        finally:
            target.close(); source.close()
        try:
            conn.execute("BEGIN IMMEDIATE")
            for correction in candidates:
                conn.execute("UPDATE event_merge_archive SET canonical_event_id=? WHERE archive_id=? AND canonical_event_id=?",
                             (correction["to"], correction["archive_id"], correction["from"]))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        total_after = conn.execute("SELECT COUNT(*) FROM event_merge_archive").fetchone()[0]
        digest_after = _payload_digest(conn)
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        foreign_keys = [tuple(r) for r in conn.execute("PRAGMA foreign_key_check")]
        bad_refs = conn.execute(
            "SELECT COUNT(*) FROM event_merge_archive a WHERE NOT EXISTS "
            "(SELECT 1 FROM events e WHERE e.event_id=a.canonical_event_id)"
        ).fetchone()[0]
        if total_after != total_before or digest_after != digest_before or integrity != "ok" or foreign_keys or bad_refs:
            raise RuntimeError("Post-repair validation failed; restore the created backup before further use.")
        result.update({"backup": str(backup_path), "updated_count": len(candidates),
                       "archive_rows_after": total_after, "row_json_sha256_after": digest_after,
                       "integrity_check": integrity, "foreign_key_violations": foreign_keys,
                       "canonical_references_missing": bad_refs})
        return result
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=DATABASE_PATH)
    parser.add_argument("--apply", action="store_true", help="Apply corrections after taking a backup.")
    parser.add_argument("--confirm", default="", help='Must equal "REPAIR ARCHIVE REFERENCES" with --apply.')
    parser.add_argument("--backup", type=Path, help="Optional backup file path.")
    args = parser.parse_args()
    if DATABASE_URL.casefold().startswith(("postgresql://", "postgresql+psycopg://", "postgres://")):
        raise SystemExit("SQLite-only command. No PostgreSQL connection or changes were attempted.")
    if args.apply and args.confirm != "REPAIR ARCHIVE REFERENCES":
        raise SystemExit('Refusing to apply without --confirm "REPAIR ARCHIVE REFERENCES".')
    print(json.dumps(repair(args.database, apply=args.apply, backup_path=args.backup), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
