"""SQLite connections, schema setup, and database-backed lap access."""

from __future__ import annotations

import os
import json
import sqlite3
import re
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATABASE_DIR = PROJECT_ROOT / "database"
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql://" + DATABASE_URL[len("postgres://"):]
if "F1_DATABASE_PATH" in os.environ:
    DATABASE_PATH = Path(os.environ["F1_DATABASE_PATH"])
elif DATABASE_URL.startswith("sqlite:////"):
    DATABASE_PATH = Path("/" + DATABASE_URL[len("sqlite:////"):])
elif DATABASE_URL.startswith("sqlite:///"):
    DATABASE_PATH = Path(DATABASE_URL[len("sqlite:///"):])
else:
    DATABASE_PATH = Path(DATABASE_DIR / "f1_strategy.db")
SCHEMA_PATH = DATABASE_DIR / "schema.sql"
_MIXED_CASE_COLUMNS = (
    "Season", "Round", "Race", "EventName", "OfficialEventName", "Circuit", "Country", "Location",
    "EventDate", "RaceLaps", "Driver", "DriverName", "DriverNumber", "Team", "Compound", "LapNumber",
    "TyreLife", "Stint", "LapTime", "IsAccurate", "Deleted", "TrackStatus", "FreshTyre", "PitInTime",
    "PitOutTime", "Position",
)


def _postgres_identifiers(sql: str) -> str:
    """Preserve the existing FastF1 mixed-case lap columns in PostgreSQL."""
    tokens = "|".join(sorted(_MIXED_CASE_COLUMNS, key=len, reverse=True))
    pattern = re.compile(r"('(?:''|[^'])*')|(?<![\w\"])(" + tokens + r")(?![\w\"])")
    return pattern.sub(lambda match: match.group(1) or f'"{match.group(2)}"', sql)


class _PgRow(dict):
    """Mapping row with sqlite-like numeric indexing for existing callers."""
    def __getitem__(self, key):
        if isinstance(key, int):
            return tuple(self.values())[key]
        return super().__getitem__(key)


class _PgCursor:
    def __init__(self, cursor): self._cursor = cursor
    @property
    def rowcount(self): return self._cursor.rowcount
    @property
    def lastrowid(self): return None
    def fetchone(self):
        row = self._cursor.fetchone()
        return None if row is None else _PgRow(zip((column.name for column in self._cursor.description), row))
    def fetchall(self): return [_PgRow(zip((column.name for column in self._cursor.description), row)) for row in self._cursor.fetchall()]
    def __iter__(self):
        for row in self._cursor:
            yield _PgRow(zip((column.name for column in self._cursor.description), row))


class _PostgresConnection:
    """Minimal DB-API compatibility for the project's existing qmark SQL."""
    def __init__(self, raw): self.raw = raw
    def __enter__(self): return self
    def commit(self): self.raw.execute("COMMIT")
    def close(self): self.raw.close()
    def __exit__(self, exc_type, exc, _tb):
        try:
            self.raw.execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            self.raw.close()
    @staticmethod
    def _sql(query: str) -> str:
        sql = _postgres_identifiers(str(query).strip())
        sql = re.sub(r"^INSERT\s+OR\s+IGNORE\s+INTO", "INSERT INTO", sql, flags=re.I)
        sql = re.sub(r"^INSERT\s+OR\s+REPLACE\s+INTO", "INSERT INTO", sql, flags=re.I)
        sql = sql.replace("BEGIN IMMEDIATE", "BEGIN")
        if "INSERT OR IGNORE" in str(query).upper() and "ON CONFLICT" not in sql.upper():
            sql += " ON CONFLICT DO NOTHING"
        if "INSERT OR REPLACE" in str(query).upper() and "ON CONFLICT" not in sql.upper():
            match = re.search(r"INSERT INTO\s+(\w+)\s*\(([^)]+)\)", sql, re.I)
            if match:
                table = match.group(1)
                columns = [col.strip() for col in match.group(2).split(",")]
                key = {"app_metadata": "key", "historical_feature_cache": "cache_key"}.get(table)
                if key and key in columns:
                    updates = ",".join(f"{col}=EXCLUDED.{col}" for col in columns if col != key)
                    sql += f" ON CONFLICT ({key}) DO UPDATE SET {updates}"
        return sql.replace("?", "%s")
    def execute(self, query, params=()):
        cursor = self.raw.cursor()
        cursor.execute(self._sql(query), params or ())
        return _PgCursor(cursor)
    def executemany(self, query, seq):
        cursor = self.raw.cursor()
        cursor.executemany(self._sql(query), seq)
        return _PgCursor(cursor)
    @staticmethod
    def _split_sql_statements(script: str) -> list[str]:
        statements = []
        buffer = []
        single = False
        double = False
        line_comment = False
        block_depth = 0
        dollar_tag = None
        i = 0

        while i < len(script):
            ch = script[i]
            nxt = script[i + 1] if i + 1 < len(script) else ""

            if line_comment:
                buffer.append(ch)
                if ch == "\n":
                    line_comment = False
                i += 1
                continue

            if block_depth:
                if ch == "/" and nxt == "*":
                    buffer.extend((ch, nxt))
                    block_depth += 1
                    i += 2
                elif ch == "*" and nxt == "/":
                    buffer.extend((ch, nxt))
                    block_depth -= 1
                    i += 2
                else:
                    buffer.append(ch)
                    i += 1
                continue

            if dollar_tag is not None:
                if script.startswith(dollar_tag, i):
                    buffer.append(dollar_tag)
                    i += len(dollar_tag)
                    dollar_tag = None
                else:
                    buffer.append(ch)
                    i += 1
                continue

            if single:
                buffer.append(ch)
                if ch == "'":
                    if nxt == "'":
                        buffer.append(nxt)
                        i += 2
                        continue
                    single = False
                i += 1
                continue

            if double:
                buffer.append(ch)
                if ch == '"':
                    if nxt == '"':
                        buffer.append(nxt)
                        i += 2
                        continue
                    double = False
                i += 1
                continue

            if ch == "-" and nxt == "-":
                buffer.extend((ch, nxt))
                line_comment = True
                i += 2
                continue

            if ch == "/" and nxt == "*":
                buffer.extend((ch, nxt))
                block_depth = 1
                i += 2
                continue

            if ch == "'":
                buffer.append(ch)
                single = True
                i += 1
                continue

            if ch == '"':
                buffer.append(ch)
                double = True
                i += 1
                continue

            if ch == "$":
                import re
                match = re.match(
                    r"\$(?:[A-Za-z_][A-Za-z0-9_]*)?\$",
                    script[i:]
                )
                if match:
                    dollar_tag = match.group(0)
                    buffer.append(dollar_tag)
                    i += len(dollar_tag)
                    continue

            if ch == ";":
                statements.append("".join(buffer))
                buffer = []
                i += 1
                continue

            buffer.append(ch)
            i += 1

        if "".join(buffer).strip():
            statements.append("".join(buffer))

        return statements

    def executescript(self, script):
        cursor = self.raw.cursor()

        for statement in self._split_sql_statements(script):
            statement = statement.strip()
            if not statement:
                continue

            probe = re.sub(
                r"\A(?:\s+|--[^\r\n]*(?:\r?\n|\Z)|/\*.*?\*/)*",
                "",
                statement,
                flags=re.S
            )

            if not probe or probe.upper().startswith("PRAGMA"):
                continue

            statement = re.sub(
                r"INTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT",
                "BIGSERIAL PRIMARY KEY",
                statement,
                flags=re.I
            )

            statement = _postgres_identifiers(statement)
            cursor.execute(statement)

        return _PgCursor(cursor)

    def rollback(self): self.raw.rollback()
    def commit(self): self.raw.commit()
    def close(self): self.raw.close()


def _postgres():
    if not DATABASE_URL:
        return False
    return DATABASE_URL.casefold().startswith(("postgresql://", "postgresql+psycopg://"))


def is_postgres() -> bool:
    return _postgres()


def connect(*, row_factory: bool = True):
    if _postgres():
        try:
            import psycopg
        except ImportError as error:
            raise RuntimeError("DATABASE_URL selects PostgreSQL but psycopg is not installed; install requirements-runtime.txt.") from error
        raw = psycopg.connect(DATABASE_URL.replace("postgresql+psycopg://", "postgresql://"), autocommit=True)
        raw.execute("BEGIN")
        return _PostgresConnection(raw)
    if DATABASE_URL and not DATABASE_URL.startswith("sqlite:///"):
        raise ValueError("DATABASE_URL must use PostgreSQL or SQLite; unsupported database URL scheme.")
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE_PATH, timeout=30)
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 30000")
    connection.execute("PRAGMA journal_mode = WAL")
    if row_factory:
        connection.row_factory = sqlite3.Row
    return connection


def initialize_schema() -> None:
    if _postgres():
        with connect() as connection:
            connection.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
            # Safe additive upgrades for databases created before these columns existed.
            connection.execute("ALTER TABLE tyre_performance ADD COLUMN IF NOT EXISTS degradation_std REAL")
            for name, declaration in (("race_laps_source", "TEXT"), ("race_laps_sample_size", "INTEGER"), ("race_laps_confidence", "TEXT"), ("race_laps_uncertainty", "TEXT")):
                connection.execute(f"ALTER TABLE events ADD COLUMN IF NOT EXISTS {name} {declaration}")
            from services.database_migrations import apply_migrations
            apply_migrations(connection)
        return
    with connect() as connection:
        connection.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        from services.database_migrations import apply_migrations
        apply_migrations(connection)
        # CREATE TABLE IF NOT EXISTS does not update an existing database. Keep
        # the on-disk schema compatible with fields added to the import contract.
        tyre_columns = {
            str(row[1]).lower()
            for row in connection.execute("PRAGMA table_info(tyre_performance)")
        }
        if "degradation_std" not in tyre_columns:
            connection.execute(
                "ALTER TABLE tyre_performance ADD COLUMN degradation_std REAL"
            )
        event_columns = {str(row[1]).lower() for row in connection.execute("PRAGMA table_info(events)")}
        for name, declaration in (
            ("race_laps_source", "TEXT"),
            ("race_laps_sample_size", "INTEGER"),
            ("race_laps_confidence", "TEXT"),
            ("race_laps_uncertainty", "TEXT"),
        ):
            if name not in event_columns:
                connection.execute(f"ALTER TABLE events ADD COLUMN {name} {declaration}")
        # Older packaged databases predate the cutoff-version table. Seed their
        # existing race dates with the current import marker so valid bundles
        # remain addressable until a later race is appended or data is rebuilt.
        version_count = int(connection.execute("SELECT COUNT(*) FROM event_data_versions").fetchone()[0])
        lap_count = int(connection.execute("SELECT COUNT(*) FROM laps").fetchone()[0])
        if version_count == 0 and lap_count:
            marker = connection.execute(
                "SELECT value FROM app_metadata WHERE key='imported_at_utc'"
            ).fetchone()
            seed = str(marker[0]) if marker else "unversioned"
            dates = [str(row[0])[:10] for row in connection.execute(
                "SELECT DISTINCT EventDate FROM laps WHERE EventDate IS NOT NULL AND TRIM(EventDate)<>'' ORDER BY EventDate"
            )]
            connection.executemany(
                "INSERT OR IGNORE INTO event_data_versions(event_date,cumulative_version) VALUES (?,?)",
                [(day, seed) for day in dates],
            )


def table_count(table: str) -> int:
    allowed = {
        "events", "laps", "event_drivers", "pit_transitions", "weather_observations",
        "tyre_performance", "tyre_degradation", "circuit_history_laps", "circuit_history_pit_stops",
    }
    if table not in allowed:
        raise ValueError("Unknown database table.")
    with connect() as connection:
        return int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def laps_frame(*, before: str | None = None) -> pd.DataFrame:
    query = "SELECT l.* FROM laps AS l"
    params: tuple[object, ...] = ()
    if before:
        query += " WHERE l.EventDate < ?"
        params = (before[:10],)
    query += " ORDER BY l.Season, l.Round, l.Driver, l.LapNumber"
    return _read_sql(query, params)


def driver_laps_frame(driver: str, *, before: str | None = None) -> pd.DataFrame:
    """Load only one driver's usable pre-cutoff history for a prediction request."""
    query = "SELECT l.* FROM laps AS l WHERE UPPER(l.Driver)=?"
    params: list[object] = [str(driver).strip().upper()]
    if before:
        query += " AND l.EventDate < ?"
        params.append(str(before)[:10])
    query += " ORDER BY l.EventDate, l.Season, l.Round, l.LapNumber"
    return _read_sql(query, tuple(params))


def team_laps_frame(team: str, *, before: str | None = None) -> pd.DataFrame:
    """Load a team's observed pre-cutoff laps for a confirmed rookie fallback.

    These rows are used only when the selected driver has no personal F1 laps;
    the prediction response labels them as a team/teammate proxy.
    """
    label = str(team or "").strip()
    if not label:
        return pd.DataFrame()
    query = "SELECT l.* FROM laps AS l WHERE LOWER(TRIM(l.Team))=LOWER(TRIM(?))"
    params: list[object] = [label]
    if before:
        query += " AND l.EventDate < ?"
        params.append(str(before)[:10])
    query += " ORDER BY l.EventDate, l.Season, l.Round, l.LapNumber"
    return _read_sql(query, tuple(params))


def event_driver(event_id: str, driver: str) -> dict | None:
    """Return a driver proven to have participated by roster or lap observations."""
    code = str(driver).strip().upper()
    with connect() as connection:
        row = connection.execute(
            "SELECT * FROM event_drivers WHERE event_id=? AND UPPER(driver_code)=?",
            (str(event_id), code),
        ).fetchone()
        if row:
            return dict(row)
        observed = connection.execute(
            "SELECT UPPER(TRIM(Driver)) AS driver_code, "
            "MAX(NULLIF(TRIM(DriverName), '')) AS driver_name, "
            "MAX(NULLIF(TRIM(DriverNumber), '')) AS driver_number, "
            "MAX(NULLIF(TRIM(Team), '')) AS team "
            "FROM laps WHERE event_id=? AND UPPER(TRIM(Driver))=? "
            "GROUP BY UPPER(TRIM(Driver))",
            (str(event_id), code),
        ).fetchone()
    return {**dict(observed), "entry_status": "observed in imported race lap data"} if observed else None


def imported_data_version() -> str:
    """Return the import marker used to bind offline artifacts to SQLite data."""
    try:
        with connect() as connection:
            row = connection.execute("SELECT value FROM app_metadata WHERE key='imported_at_utc'").fetchone()
        if row:
            return str(row[0])
    except sqlite3.Error:
        pass
    return "unversioned"


def prediction_data_version(cutoff: str) -> str:
    """Return a precomputed data version for rows strictly before a cutoff.

    Imports refresh cumulative date fingerprints offline. This keeps event
    bundle lookup fast and lets a newly observed race affect only bundles whose
    cutoff occurs after that race.
    """
    try:
        import pandas as pd

        timestamp = pd.to_datetime(cutoff, utc=True, errors="coerce")
        if pd.isna(timestamp):
            return imported_data_version()
        cutoff_day = timestamp.strftime("%Y-%m-%d")
        include_cutoff_day = timestamp.time() != pd.Timestamp(timestamp.date(), tz="UTC").time()
        operator = "<=" if include_cutoff_day else "<"
        with connect() as connection:
            row = connection.execute(
                "SELECT cumulative_version FROM event_data_versions "
                f"WHERE event_date {operator} ? ORDER BY event_date DESC LIMIT 1",
                (cutoff_day,),
            ).fetchone()
        return str(row[0]) if row else "empty-before-cutoff"
    except Exception:
        return imported_data_version()


def event_laps(event_id: str) -> pd.DataFrame:
    return _read_sql("SELECT * FROM laps WHERE event_id = ? ORDER BY Driver, LapNumber", (event_id,))


def _read_sql(query: str, params: tuple) -> pd.DataFrame:
    if _postgres():
        from sqlalchemy import create_engine, text
        engine_url = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1) if DATABASE_URL.startswith("postgresql://") else DATABASE_URL
        engine = create_engine(engine_url)
        try:
            counter = iter(range(len(params)))
            sql = re.sub(r"\?", lambda _m: f":p{next(counter)}", _postgres_identifiers(query))
            named = {f"p{i}": value for i, value in enumerate(params)}
            with engine.connect() as connection:
                return pd.read_sql_query(text(sql), connection, params=named)
        finally:
            engine.dispose()
    with connect() as connection:
        return pd.read_sql_query(query, connection, params=params)


def get_event(event_id: str) -> dict | None:
    with connect() as connection:
        row = connection.execute("SELECT * FROM events WHERE event_id = ?", (event_id,)).fetchone()
    return dict(row) if row else None


def get_feature_cache(cache_key: str) -> dict | None:
    """Read one versioned aggregate payload stored in SQLite."""
    with connect() as connection:
        row = connection.execute(
            "SELECT payload_json FROM historical_feature_cache WHERE cache_key=?",
            (str(cache_key),),
        ).fetchone()
    if row is None:
        return None
    try:
        value = json.loads(row["payload_json"])
        return value if isinstance(value, dict) else None
    except (TypeError, json.JSONDecodeError):
        return None


def put_feature_cache(cache_key: str, payload: dict) -> None:
    """Persist computed aggregates so future requests skip the full lap scan."""
    safe = json.dumps(payload, ensure_ascii=False, default=_json_default)
    with connect() as connection:
        connection.execute(
            "INSERT OR REPLACE INTO historical_feature_cache(cache_key, created_at, payload_json) VALUES (?, ?, ?)",
            (str(cache_key), datetime.now(timezone.utc).isoformat(), safe),
        )


def _json_default(value):
    if hasattr(value, "item"):
        return value.item()
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)
