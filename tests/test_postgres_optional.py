"""Optional integration checks for a disposable PostgreSQL test database."""
from __future__ import annotations

import os

import pytest

from services import database


POSTGRES_URL = os.getenv("F1_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not POSTGRES_URL, reason="Set F1_TEST_POSTGRES_URL to a disposable PostgreSQL test database.")


def test_postgres_schema_connection_row_compatibility_and_rollback(monkeypatch):
    monkeypatch.setattr(database, "DATABASE_URL", POSTGRES_URL)
    database.initialize_schema()
    table = "codex_postgres_compatibility_test"
    try:
        with database.connect() as connection:
            connection.execute(f'CREATE TABLE IF NOT EXISTS "{table}" (key TEXT PRIMARY KEY, value TEXT)')
            connection.execute(f'DELETE FROM "{table}"')
            connection.execute(f'INSERT INTO "{table}"(key,value) VALUES(?,?)', ("keep", "value"))
        with database.connect() as connection:
            row = connection.execute(f'SELECT key,value FROM "{table}" WHERE key=?', ("keep",)).fetchone()
            assert row[0] == "keep"
            assert row["value"] == "value"
        with pytest.raises(RuntimeError, match="forced rollback"):
            with database.connect() as connection:
                connection.execute(f'INSERT INTO "{table}"(key,value) VALUES(?,?)', ("rollback", "no"))
                raise RuntimeError("forced rollback")
        with database.connect() as connection:
            assert connection.execute(f'SELECT COUNT(*) FROM "{table}" WHERE key=?', ("rollback",)).fetchone()[0] == 0
    finally:
        with database.connect() as connection:
            connection.execute(f'DROP TABLE IF EXISTS "{table}"')


def test_postgres_rounds_floating_point_averages_after_numeric_cast(monkeypatch):
    monkeypatch.setattr(database, "DATABASE_URL", POSTGRES_URL)
    with database.connect() as connection:
        row = connection.execute(
            "SELECT ROUND(CAST(AVG(metric_value) AS NUMERIC),2) rounded "
            "FROM (SELECT CAST(? AS DOUBLE PRECISION) metric_value "
            "UNION ALL SELECT CAST(? AS DOUBLE PRECISION)) samples",
            (1.235, 1.235),
        ).fetchone()

    assert float(row["rounded"]) == 1.24
