"""Copy a local SQLite snapshot to DATABASE_URL without replacing target rows."""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
from pathlib import Path


def _order_tables(connection: sqlite3.Connection, tables: list[str]) -> list[str]:
    pending = set(tables)
    all_tables = set(tables)
    ordered: list[str] = []

    # These dependencies exist in PostgreSQL even if the source SQLite
    # database does not declare the corresponding foreign keys.
    target_parent_overrides = {
        "event_aliases": {"events"},
        "event_merge_archive": {"events"},
    }

    while pending:
        ready = []

        for table in sorted(pending):
            source_parents = {
                str(row[2])
                for row in connection.execute(
                    f'PRAGMA foreign_key_list("{table}")'
                )
                if str(row[2]) in all_tables and str(row[2]) != table
            }

            target_parents = target_parent_overrides.get(table, set())
            required_parents = (source_parents | target_parents) & all_tables

            if required_parents.issubset(set(ordered)):
                ready.append(table)

        if not ready:
            raise RuntimeError(
                "Table dependency cycle detected while preparing PostgreSQL export."
            )

        ordered.extend(ready)
        pending.difference_update(ready)

    return ordered


def copy_sqlite_to_postgres(source_path: str, database_url: str) -> dict[str, int]:
    if not database_url.startswith(("postgresql://", "postgresql+psycopg://", "postgres://")):
        raise ValueError("DATABASE_URL must be a PostgreSQL URL.")
    from services import database
    previous = database.DATABASE_URL
    database.DATABASE_URL = database_url.replace("postgres://", "postgresql://", 1)
    try:
        database.initialize_schema()
        source_uri = Path(source_path).resolve().as_uri() + "?mode=ro"
        with sqlite3.connect(source_uri, uri=True) as source:
            source.execute("PRAGMA query_only=ON")
            source.row_factory = sqlite3.Row
            tables = [str(row[0]) for row in source.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            counts: dict[str, int] = {}
            with database.connect() as target:
                for table in _order_tables(source, tables):
                    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
                        continue
                    source_columns = [str(row[1]) for row in source.execute(f'PRAGMA table_info("{table}")')]
                    valid = [name for name in source_columns if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)]
                    target_names = {str(row[0]) for row in target.execute(
                        "SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name=?", (table,)
                    )}
                    columns = [name for name in valid if name in target_names]
                    if not columns:
                        continue
                    quoted = ",".join(f'"{name}"' for name in columns)
                    marks = ",".join("?" for _ in columns)
                    rows = source.execute(f'SELECT {quoted} FROM "{table}"').fetchall()
                    if rows:
                        target.executemany(f'INSERT INTO "{table}" ({quoted}) VALUES ({marks}) ON CONFLICT DO NOTHING',
                                            [tuple(row[name] for name in columns) for row in rows])
                    if "id" in columns:
                        target.execute(
                            "SELECT setval(pg_get_serial_sequence(?, 'id'), COALESCE(MAX(id),1), MAX(id) IS NOT NULL) FROM \"" + table + "\"",
                            (table,)
                        )
                    counts[table] = len(rows)
            return counts
    finally:
        database.DATABASE_URL = previous


def main() -> int:
    parser = argparse.ArgumentParser(description="Additively copy SQLite records into a PostgreSQL database.")
    parser.add_argument("--sqlite", required=True, help="Source SQLite file; it is read only and never modified.")
    args = parser.parse_args()
    database_url = os.getenv("DATABASE_URL", "")
    if not database_url:
        parser.error("Set DATABASE_URL to the PostgreSQL target connection string.")
    result = copy_sqlite_to_postgres(args.sqlite, database_url)
    print("Copied row counts (existing target keys were preserved):")
    for table, count in sorted(result.items()): print(f"{table}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
