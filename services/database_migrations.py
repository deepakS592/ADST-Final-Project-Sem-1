"""Forward-only additive SQL migrations shared by SQLite and PostgreSQL."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

from services.database import PROJECT_ROOT

MIGRATIONS_DIR = PROJECT_ROOT / "database" / "migrations"


def apply_migrations(connection) -> list[int]:
    """Apply ordered additive SQL files, recording each in the same transaction."""
    connection.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at_utc TEXT NOT NULL)"
    )
    existing = connection.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
    if not existing:
        now = datetime.now(timezone.utc).isoformat()
        connection.execute("INSERT INTO schema_migrations(version,name,applied_at_utc) VALUES(1,?,?)", ("existing schema baseline", now))
        connection.execute("INSERT INTO schema_migrations(version,name,applied_at_utc) VALUES(2,?,?)", ("canonical platform tables", now))
        existing = [(1,), (2,)]
    current = max(int(row[0]) for row in existing)
    applied: list[int] = []
    for path in sorted(MIGRATIONS_DIR.glob("[0-9][0-9][0-9]_*.sql")):
        match = re.match(r"(\d{3})_(.+)\.sql$", path.name)
        if not match:
            continue
        version = int(match.group(1))
        if version <= current:
            continue
        sql = path.read_text(encoding="utf-8")
        for statement in sql.split(";"):
            statement = statement.strip()
            if statement:
                connection.execute(statement)
        connection.execute(
            "INSERT INTO schema_migrations(version,name,applied_at_utc) VALUES(?,?,?)",
            (version, match.group(2).replace("_", " "), datetime.now(timezone.utc).isoformat()),
        )
        applied.append(version)
        current = version
    return applied
