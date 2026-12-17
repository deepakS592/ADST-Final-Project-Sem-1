"""Offline-only access to historical race laps and calendar rows from Jolpica F1."""

from __future__ import annotations

import json
import hashlib
import logging
import sqlite3
import time
from datetime import date
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


API_ROOT = "https://api.jolpi.ca/ergast/f1"
USER_AGENT = "F1PitStopStrategy/1.1 (offline historical data import)"
PAGE_SIZE = 100
PROJECT_ROOT = Path(__file__).resolve().parent
LOGGER = logging.getLogger(__name__)


class JolpicaError(RuntimeError):
    """Raised when the external race-history service cannot return usable data."""


class JolpicaF1Client:
    """Small paginated client for the public Ergast-compatible Jolpica API."""

    def __init__(
        self, *, timeout: float = 30.0, cache_path: str | Path | None = None,
        cache: bool = True, cache_ttl_seconds: int | None = None,
    ):
        self.timeout = float(timeout)
        self._last_request_at = 0.0
        self.cache_path = Path(cache_path) if cache_path is not None else PROJECT_ROOT / "cache" / "jolpica_responses.sqlite3"
        self.cache_enabled = bool(cache)
        self.cache_ttl_seconds = cache_ttl_seconds
        self.retry_count = 0
        self.requests_made = 0

    def _cache_key(self, route: str, params: dict[str, Any]) -> str:
        canonical = json.dumps({"route": route.lstrip("/"), "params": params}, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _cache_ttl(self, route: str) -> int:
        if self.cache_ttl_seconds is not None:
            return max(0, int(self.cache_ttl_seconds))
        first = route.strip("/").split("/", 1)[0]
        try:
            season = int(first)
        except ValueError:
            return 3600
        if season < date.today().year:
            return 30 * 24 * 3600
        if season > date.today().year:
            return 6 * 3600
        return 1800

    def _read_cache(self, key: str) -> dict[str, Any] | None:
        if not self.cache_enabled:
            return None
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(self.cache_path, timeout=5) as connection:
                connection.execute("CREATE TABLE IF NOT EXISTS provider_json_cache(cache_key TEXT PRIMARY KEY, expires_at REAL NOT NULL, payload TEXT NOT NULL)")
                row = connection.execute("SELECT expires_at,payload FROM provider_json_cache WHERE cache_key=?", (key,)).fetchone()
            if row and float(row[0]) > time.time():
                value = json.loads(row[1])
                if isinstance(value, dict):
                    return value
        except (OSError, sqlite3.Error, TypeError, ValueError, json.JSONDecodeError):
            LOGGER.debug("Jolpica response cache read failed", exc_info=True)
        return None

    def _write_cache(self, key: str, payload: dict[str, Any], ttl: int) -> None:
        if not self.cache_enabled or ttl <= 0:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(self.cache_path, timeout=5) as connection:
                connection.execute("CREATE TABLE IF NOT EXISTS provider_json_cache(cache_key TEXT PRIMARY KEY, expires_at REAL NOT NULL, payload TEXT NOT NULL)")
                connection.execute("DELETE FROM provider_json_cache WHERE expires_at<=?", (time.time(),))
                connection.execute(
                    "INSERT INTO provider_json_cache(cache_key,expires_at,payload) VALUES (?,?,?) "
                    "ON CONFLICT(cache_key) DO UPDATE SET expires_at=excluded.expires_at,payload=excluded.payload",
                    (key, time.time() + ttl, json.dumps(payload, ensure_ascii=False, separators=(",", ":"))),
                )
        except (OSError, sqlite3.Error, TypeError, ValueError):
            LOGGER.debug("Jolpica response cache write failed", exc_info=True)

    def _invalidate_cache(self, route: str, params: dict[str, Any]) -> None:
        if not self.cache_enabled:
            return
        try:
            with sqlite3.connect(self.cache_path, timeout=5) as connection:
                connection.execute("DELETE FROM provider_json_cache WHERE cache_key=?", (self._cache_key(route, params),))
        except (OSError, sqlite3.Error):
            pass

    def _get_json(self, route: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        query = {"limit": PAGE_SIZE, **(params or {})}
        cache_key = self._cache_key(route, query)
        cached = self._read_cache(cache_key)
        if cached is not None:
            return cached
        url = f"{API_ROOT}/{route.lstrip('/')}?{urlencode(query)}"
        request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        payload = None
        for attempt in range(4):
            wait = 0.30 - (time.monotonic() - self._last_request_at)
            if wait > 0:
                time.sleep(wait)
            try:
                self.requests_made += 1
                with urlopen(request, timeout=self.timeout) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                self._last_request_at = time.monotonic()
                break
            except HTTPError as error:
                self._last_request_at = time.monotonic()
                retryable = error.code == 429 or error.code in {500, 502, 503, 504}
                if retryable and attempt < 3:
                    self.retry_count += 1
                    retry_after = error.headers.get("Retry-After") if error.headers else None
                    try:
                        delay = max(1.0, float(retry_after))
                    except (TypeError, ValueError):
                        delay = min(30.0, 2.0 ** (attempt + 1))
                    time.sleep(delay)
                    continue
                raise JolpicaError(f"Jolpica request failed for {route}: {error}") from error
            except (URLError, TimeoutError, OSError, json.JSONDecodeError) as error:
                if attempt < 3:
                    self.retry_count += 1
                    time.sleep(min(8.0, 0.5 * (2 ** attempt)))
                    continue
                raise JolpicaError(f"Jolpica request failed for {route}: {error}") from error
        else:
            raise JolpicaError(f"Jolpica request was throttled for {route} after retries.")
        if not isinstance(payload, dict) or not isinstance(payload.get("MRData"), dict):
            raise JolpicaError(f"Jolpica returned an invalid response for {route}.")
        data = payload["MRData"]
        if not any(isinstance(data.get(name), dict) for name in ("RaceTable", "DriverTable", "ConstructorTable", "StandingsTable")):
            raise JolpicaError(f"Jolpica returned an incomplete response for {route}.")
        ttl = self._cache_ttl(route)
        self._write_cache(cache_key, data, ttl)
        return data

    def _race_pages(self, route: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        offset = 0
        while True:
            data = self._get_json(route, {"offset": offset})
            table = data.get("RaceTable") or {}
            page = table.get("Races") or []
            rows.extend(row for row in page if isinstance(row, dict))
            total = int(data.get("total") or len(rows))
            limit = max(1, int(data.get("limit") or PAGE_SIZE))
            if not page and offset < total:
                self._invalidate_cache(route, {"limit": PAGE_SIZE, "offset": offset})
                raise JolpicaError(f"Jolpica pagination ended early for {route} ({offset} of {total} records).")
            if not page or offset + limit >= total:
                return rows
            offset += limit

    def fetch_schedule(self, season: int | None = None) -> list[dict[str, Any]]:
        """Fetch calendar metadata only; no session observations are requested."""
        route = f"{int(season)}/races.json" if season is not None else "races.json"
        return self._race_pages(route)

    def _event_result_rows(self, season: int, round_number: int, endpoint: str, key: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """Read one event's result rows with the API's standard offset pagination."""
        route = f"{int(season)}/{int(round_number)}/{endpoint}.json"
        offset = 0
        meta: dict[str, Any] | None = None
        rows: dict[str, dict[str, Any]] = {}
        while True:
            data = self._get_json(route, {"offset": offset})
            races = (data.get("RaceTable") or {}).get("Races") or []
            if races:
                meta = meta or dict(races[0])
                for item in races[0].get(key) or []:
                    driver_id = str((item.get("Driver") or {}).get("driverId") or "").strip()
                    if driver_id:
                        rows[driver_id] = dict(item)
            total = int(data.get("total") or len(rows))
            limit = max(1, int(data.get("limit") or PAGE_SIZE))
            if not races and offset < total:
                self._invalidate_cache(route, {"limit": PAGE_SIZE, "offset": offset})
                raise JolpicaError(f"Jolpica pagination ended early for {route} ({offset} of {total} records).")
            if not races or offset + limit >= total:
                return meta, list(rows.values())
            offset += limit

    def fetch_results(self, season: int, round_number: int) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """Fetch race classification rows for an event ( Ergast-compatible schema )."""
        return self._event_result_rows(season, round_number, "results", "Results")

    def fetch_qualifying(self, season: int, round_number: int) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """Fetch qualifying classification where the provider has records."""
        return self._event_result_rows(season, round_number, "qualifying", "QualifyingResults")

    def fetch_season_drivers(self, season: int) -> list[dict[str, Any]]:
        return self._season_entity_rows(season, "drivers", "Drivers")

    def fetch_season_constructors(self, season: int) -> list[dict[str, Any]]:
        return self._season_entity_rows(season, "constructors", "Constructors")

    def fetch_driver_standings(self, season: int, round_number: int) -> list[dict[str, Any]]:
        return self._standings_rows(season, round_number, "driverstandings", "DriverStandings", "Driver")

    def fetch_constructor_standings(self, season: int, round_number: int) -> list[dict[str, Any]]:
        return self._standings_rows(season, round_number, "constructorstandings", "ConstructorStandings", "Constructor")

    def _standings_rows(self, season: int, round_number: int, endpoint: str, key: str, entity_key: str) -> list[dict[str, Any]]:
        route = f"{int(season)}/{int(round_number)}/{endpoint}.json"
        data = self._get_json(route)
        table = data.get("StandingsTable") or {}
        lists = table.get("StandingsLists") or []
        if not lists:
            return []
        return [dict(row) for row in lists[0].get(key, []) if isinstance(row, dict) and isinstance(row.get(entity_key), dict)]

    def _season_entity_rows(self, season: int, endpoint: str, key: str) -> list[dict[str, Any]]:
        route = f"{int(season)}/{endpoint}.json"
        offset = 0
        found: dict[str, dict[str, Any]] = {}
        while True:
            data = self._get_json(route, {"offset": offset})
            table_name = "DriverTable" if key == "Drivers" else "ConstructorTable"
            entity_table = data.get(table_name) or {}
            direct = entity_table.get(key) or []
            races = (data.get("RaceTable") or {}).get("Races") or []
            page = list(direct)
            if not page:
                for race in races:
                    page.extend(race.get(key) or [])
            for item in page:
                entity_id = str(item.get("driverId") or item.get("constructorId") or "").strip()
                if entity_id:
                    found[entity_id] = dict(item)
            total = int(entity_table.get("total") or data.get("total") or len(found))
            limit = max(1, int(data.get("limit") or PAGE_SIZE))
            if not page and offset < total:
                self._invalidate_cache(route, {"limit": PAGE_SIZE, "offset": offset})
                raise JolpicaError(f"Jolpica pagination ended early for {route} ({offset} of {total} records).")
            if not page or offset + limit >= total:
                return list(found.values())
            offset += limit

    def fetch_laps(self, season: int, round_number: int) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """Fetch completed race lap times, paging through driver-lap records."""
        route = f"{int(season)}/{int(round_number)}/laps.json"
        offset = 0
        race_meta: dict[str, Any] | None = None
        laps: dict[tuple[int, str], dict[str, Any]] = {}
        while True:
            data = self._get_json(route, {"offset": offset})
            table = data.get("RaceTable") or {}
            races = table.get("Races") or []
            if races and race_meta is None:
                race_meta = dict(races[0])
            if races:
                for lap in races[0].get("Laps") or []:
                    lap_number = int(lap.get("number") or 0)
                    for timing in lap.get("Timings") or []:
                        driver = str(timing.get("driverId") or "").strip().casefold()
                        lap_seconds = _parse_lap_seconds(timing.get("time"))
                        if lap_number <= 0 or not driver or lap_seconds is None:
                            continue
                        laps[(lap_number, driver)] = {
                            "driver": driver,
                            "lap_number": lap_number,
                            "lap_time": lap_seconds,
                            "position": _number(timing.get("position")),
                        }
            total = int(data.get("total") or 0)
            limit = max(1, int(data.get("limit") or PAGE_SIZE))
            if not races and offset < total:
                self._invalidate_cache(route, {"limit": PAGE_SIZE, "offset": offset})
                raise JolpicaError(f"Jolpica lap pagination ended early for {route} ({offset} of {total} records).")
            if not races or offset + limit >= total:
                break
            offset += limit
        return race_meta, list(laps.values())

    def fetch_pit_stops(self, season: int, round_number: int) -> list[dict[str, Any]]:
        """Fetch observed race pit stops (available from 2011 in this source)."""
        route = f"{int(season)}/{int(round_number)}/pitstops.json"
        rows: list[dict[str, Any]] = []
        offset = 0
        while True:
            data = self._get_json(route, {"offset": offset})
            races = (data.get("RaceTable") or {}).get("Races") or []
            page: list[dict[str, Any]] = []
            if races:
                for pit in races[0].get("PitStops") or []:
                    driver = str(pit.get("driverId") or "").strip().casefold()
                    lap = _number(pit.get("lap"))
                    stop = _number(pit.get("stop"))
                    if driver and lap is not None:
                        page.append({
                            "driver": driver,
                            "pit_lap": int(lap),
                            "stop_number": int(stop) if stop is not None else None,
                            "duration_seconds": _parse_lap_seconds(pit.get("duration")),
                        })
            rows.extend(page)
            total = int(data.get("total") or len(rows))
            limit = max(1, int(data.get("limit") or PAGE_SIZE))
            if not races and offset < total:
                self._invalidate_cache(route, {"limit": PAGE_SIZE, "offset": offset})
                raise JolpicaError(f"Jolpica pit-stop pagination ended early for {route} ({offset} of {total} records).")
            if not races or offset + limit >= total:
                return rows
            offset += limit


def _number(value: Any) -> float | None:
    try:
        result = float(value)
        return result if result == result else None
    except (TypeError, ValueError):
        return None


def _parse_lap_seconds(value: Any) -> float | None:
    """Parse lap/pit durations such as ``1:32.800`` or ``20.655``."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parts = [float(part) for part in text.split(":")]
    except ValueError:
        return None
    seconds = 0.0
    for part in parts:
        seconds = seconds * 60.0 + part
    return seconds if seconds > 0 else None


def race_date(row: dict[str, Any]) -> date | None:
    try:
        return date.fromisoformat(str(row.get("date", ""))[:10])
    except ValueError:
        return None


def circuit_fields(row: dict[str, Any]) -> tuple[str, str, str]:
    circuit = row.get("Circuit") or {}
    location = circuit.get("Location") or {}
    return (
        str(circuit.get("circuitName") or "").strip(),
        str(location.get("country") or "").strip(),
        str(location.get("locality") or "").strip(),
    )
