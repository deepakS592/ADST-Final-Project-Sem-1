"""Preview, validate, or explicitly apply the operator-run PostgreSQL migration.

This command is never called by Flask startup. Dry-run does not read credentials
or connect. Apply requires DATABASE_URL and a typed confirmation phrase.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MIGRATION = PROJECT_ROOT / "database" / "postgres_migrations" / "001_canonical_event_identity.sql"
CONFIRM = "APPLY F1 PITWALL POSTGRES MIGRATION 001"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Apply after validation; default is offline dry-run.")
    parser.add_argument("--confirm", default="", help="Exact required confirmation phrase.")
    parser.add_argument("--validate", action="store_true", help="Connect read-only and report preflight only.")
    args = parser.parse_args()
    sql = MIGRATION.read_text(encoding="utf-8")
    if not args.apply and not args.validate:
        print("DRY RUN (offline): no database connection made; migration would execute:\n")
        print(sql)
        print(f"Apply only after a provider-native backup: --apply --confirm \"{CONFIRM}\"")
        return 0
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url.startswith(("postgresql://", "postgres://", "postgresql+psycopg://")):
        raise SystemExit("DATABASE_URL must explicitly select PostgreSQL. No database was contacted.")
    if args.apply and args.confirm != CONFIRM:
        raise SystemExit(f'Refusing to apply without --confirm "{CONFIRM}".')
    import psycopg
    url = url.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(url) as conn:
        conn.execute("BEGIN")
        duplicate_rounds = conn.execute(
            "SELECT season,round,COUNT(*) FROM events GROUP BY season,round HAVING COUNT(*)>1"
        ).fetchall()
        if duplicate_rounds:
            raise SystemExit(f"Preflight failed: duplicate season/round rows exist: {duplicate_rounds[:10]}")
        alias_orphans = conn.execute(
            "SELECT COUNT(*) FROM event_aliases a LEFT JOIN events e ON e.event_id=a.event_id WHERE e.event_id IS NULL"
        ).fetchone()[0] if conn.execute("SELECT to_regclass('public.event_aliases')").fetchone()[0] else 0
        if alias_orphans:
            raise SystemExit(f"Preflight failed: {alias_orphans} event aliases reference missing events.")
        if args.validate:
            print(f"Preflight OK: no duplicate season/round rows; alias orphans={alias_orphans}. No changes applied.")
            conn.rollback()
            return 0
        # Apply additive DDL and missing foreign keys in one transaction.
        conn.execute(sql, prepare=False)
        constraints = conn.execute(
            "SELECT conname FROM pg_constraint WHERE conrelid='event_aliases'::regclass AND contype='f'"
        ).fetchall()
        names = {str(row[0]) for row in constraints}
        if "fk_event_aliases_event" not in names:
            conn.execute("ALTER TABLE event_aliases ADD CONSTRAINT fk_event_aliases_event FOREIGN KEY(event_id) REFERENCES events(event_id) ON DELETE CASCADE")
        constraints = conn.execute(
            "SELECT conname FROM pg_constraint WHERE conrelid='event_merge_archive'::regclass AND contype='f'"
        ).fetchall()
        names = {str(row[0]) for row in constraints}
        if "fk_event_merge_archive_canonical" not in names:
            conn.execute("ALTER TABLE event_merge_archive ADD CONSTRAINT fk_event_merge_archive_canonical FOREIGN KEY(canonical_event_id) REFERENCES events(event_id)")
        # Keep this operator migration ledger separate from startup's numbered
        # migration sequence so it cannot cause future app migrations to skip.
        conn.execute("CREATE TABLE IF NOT EXISTS operator_migrations (name TEXT PRIMARY KEY, applied_at_utc TIMESTAMPTZ NOT NULL)")
        conn.execute("INSERT INTO operator_migrations(name,applied_at_utc) VALUES('001_canonical_event_identity',CURRENT_TIMESTAMP) ON CONFLICT(name) DO NOTHING")
        fk_violations = conn.execute(
            "SELECT (SELECT COUNT(*) FROM event_aliases a LEFT JOIN events e ON e.event_id=a.event_id WHERE e.event_id IS NULL), "
            "(SELECT COUNT(*) FROM event_merge_archive a LEFT JOIN events e ON e.event_id=a.canonical_event_id WHERE e.event_id IS NULL)"
        ).fetchone()
        unique_index = conn.execute("SELECT to_regclass('public.uq_events_season_round')").fetchone()[0]
        if tuple(fk_violations) != (0, 0) or unique_index is None:
            raise RuntimeError(f"Post-migration verification failed: fk_violations={tuple(fk_violations)}, unique_index={unique_index}")
        conn.commit()
        print("Migration applied and verified: alias/archive foreign keys and unique season/round index exist.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
