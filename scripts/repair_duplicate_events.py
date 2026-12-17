"""Back up and transactionally canonicalize duplicate season/round event rows.

Only same-season/round rows with the exact same event date and normalized
circuit label are merged. Ambiguous rounds are reported and left untouched.
Conflicting child rows are retained in event_merge_archive before coalescing.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from services.database import DATABASE_PATH, DATABASE_URL


def _canon(season: int, round_number: int) -> str:
    return f"{int(season)}-{int(round_number):02d}"


def repair(database: Path, *, make_backup: bool = True) -> dict:
    database = database.resolve()
    backup = database.with_suffix(database.suffix + ".pre-event-dedup.bak")
    if make_backup:
        if backup.exists():
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            backup = database.with_suffix(database.suffix + f".pre-event-dedup-{stamp}.bak")
        src = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
        dst = sqlite3.connect(backup)
        src.backup(dst)
        dst.close(); src.close()
    conn = sqlite3.connect(database)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("CREATE TABLE IF NOT EXISTS event_aliases(alias_id INTEGER PRIMARY KEY AUTOINCREMENT,event_id TEXT NOT NULL,provider TEXT NOT NULL,provider_event_id TEXT,alias TEXT NOT NULL,event_type TEXT NOT NULL DEFAULT 'GRAND_PRIX',source TEXT,UNIQUE(event_id,provider,alias,event_type))")
    conn.execute("CREATE TABLE IF NOT EXISTS event_merge_archive(archive_id INTEGER PRIMARY KEY AUTOINCREMENT,table_name TEXT NOT NULL,old_event_id TEXT NOT NULL,canonical_event_id TEXT NOT NULL,row_json TEXT NOT NULL)")
    existing_tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    groups = conn.execute("SELECT season,round,COUNT(*) n FROM events GROUP BY season,round HAVING COUNT(*)>1").fetchall()
    merged, ambiguous = [], []
    try:
        conn.execute("BEGIN IMMEDIATE")
        for group in groups:
            rows = conn.execute("SELECT * FROM events WHERE season=? AND round=? ORDER BY event_id", (group['season'], group['round'])).fetchall()
            identity = {(str(r['event_date'] or '')[:10], re.sub(r'\\s+', ' ', str(r['circuit'] or '').strip().casefold())) for r in rows}
            if len(identity) != 1 or not next(iter(identity))[0] or not next(iter(identity))[1]:
                ambiguous.append({"season": group['season'], "round": group['round'], "event_ids": [r['event_id'] for r in rows]})
                continue
            ids = [str(r['event_id']) for r in rows]
            target = _canon(group['season'], group['round'])
            counts = {}
            for eid in ids:
                counts[eid] = sum(conn.execute(f"SELECT COUNT(*) FROM {table} WHERE event_id=?", (eid,)).fetchone()[0]
                                  for table in ("laps", "race_results", "qualifying_results", "lap_observations", "event_drivers", "pit_stops", "circuit_history_laps", "circuit_history_pit_stops") if table in existing_tables)
            keeper = max(rows, key=lambda r: (str(r['event_id']) == target, counts[str(r['event_id'])]))
            keep_id = str(keeper['event_id'])
            child_tables = [r['name'] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
                            if 'event_id' in [c['name'] for c in conn.execute(f'PRAGMA table_info("{r["name"]}")')]
                            and r['name'] not in {'events', 'event_merge_archive'}]
            for old_id in ids:
                if old_id == keep_id:
                    continue
                # Retain all source names and IDs as aliases before changing keys.
                old = conn.execute("SELECT * FROM events WHERE event_id=?", (old_id,)).fetchone()
                if not old:
                    continue
                for name in (old['race'], old['event_name'], old['official_event_name'], old_id):
                    if name:
                        conn.execute("INSERT OR IGNORE INTO event_aliases(event_id,provider,provider_event_id,alias,event_type,source) VALUES(?,?,?,?,?,?)",
                                     (keep_id, "legacy-import", old_id, str(name), "GRAND_PRIX", "pre-canonical database"))
                for table in child_tables:
                    tableq = '"' + table.replace('"', '""') + '"'
                    cols = [c['name'] for c in conn.execute(f'PRAGMA table_info({tableq})')]
                    old_rows = conn.execute(f"SELECT rowid AS __rid,* FROM {tableq} WHERE event_id=?", (old_id,)).fetchall()
                    for child in old_rows:
                        rid = child['__rid']; record = {k: child[k] for k in child.keys() if k != '__rid'}
                        try:
                            conn.execute(f"UPDATE {tableq} SET event_id=? WHERE rowid=?", (keep_id, rid))
                        except sqlite3.IntegrityError:
                            conn.execute("INSERT INTO event_merge_archive(table_name,old_event_id,canonical_event_id,row_json) VALUES(?,?,?,?)",
                                         (table, old_id, keep_id, json.dumps(record, default=str)))
                            conn.execute(f"DELETE FROM {tableq} WHERE rowid=?", (rid,))
                # Merge scalar event metadata without replacing known values.
                conn.execute("UPDATE events SET event_name=COALESCE(event_name,?),official_event_name=COALESCE(official_event_name,?),circuit=COALESCE(circuit,?),country=COALESCE(country,?),location=COALESCE(location,?),event_date=COALESCE(event_date,?),race_laps=COALESCE(race_laps,?) WHERE event_id=?",
                             (old['event_name'], old['official_event_name'], old['circuit'], old['country'], old['location'], old['event_date'], old['race_laps'], keep_id))
                conn.execute("DELETE FROM events WHERE event_id=?", (old_id,))
            if keep_id != target:
                for table in child_tables:
                    tableq = '"' + table.replace('"', '""') + '"'
                    try:
                        conn.execute(f"UPDATE {tableq} SET event_id=? WHERE event_id=?", (target, keep_id))
                    except sqlite3.IntegrityError:
                        # Unique child conflicts were already archived/coalesced
                        # while merging the old event IDs above; this is a guard.
                        raise RuntimeError(f"Could not canonicalize linked rows in {table} for {keep_id}.")
                conn.execute("UPDATE events SET event_id=? WHERE event_id=?", (target, keep_id))
                keep_id = target
            merged.append({"season": group['season'], "round": group['round'], "event_id": keep_id, "old_ids": [i for i in ids if i != keep_id]})
        # Remove exact repeated lap observations after key re-pointing. Name variants
        # remain in event_aliases; rows differing in any measured field are retained.
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='laps'").fetchone():
            cols = [c['name'] for c in conn.execute('PRAGMA table_info("laps")') if c['name'] not in {'id','event_id','Race','EventName','OfficialEventName'}]
            groupcols = ','.join('"'+c+'"' for c in cols)
            conn.execute(f"DELETE FROM laps WHERE id NOT IN (SELECT MIN(id) FROM laps GROUP BY event_id,{groupcols})")
        conn.commit()
    except Exception:
        conn.rollback(); conn.close(); raise
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    conn.close()
    return {"backup": str(backup) if make_backup else None, "merged": merged, "ambiguous": ambiguous, "integrity_check": integrity}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", type=Path, default=DATABASE_PATH)
    parser.add_argument("--no-backup", action="store_true")
    parser.add_argument("--apply", action="store_true", help="Apply changes; without this the command only reports a dry run.")
    parser.add_argument("--confirm", default="", help='Must equal "REPAIR DUPLICATE EVENTS" when --apply is used.')
    args = parser.parse_args()
    if DATABASE_URL.casefold().startswith(("postgresql://", "postgresql+psycopg://", "postgres://")):
        raise SystemExit("This repair command is SQLite-only. No PostgreSQL merge was attempted; take a provider-native backup and run a reviewed PostgreSQL migration before changing that database.")
    if not args.apply:
        print("DRY RUN: pass --apply --confirm \"REPAIR DUPLICATE EVENTS\" to commit. No database was changed.")
        return 0
    if args.confirm != "REPAIR DUPLICATE EVENTS":
        raise SystemExit('Refusing to apply without --confirm "REPAIR DUPLICATE EVENTS".')
    print(json.dumps(repair(args.database, make_backup=not args.no_backup), indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
