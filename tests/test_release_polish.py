import json
import hashlib
import os
import subprocess
import sys
from pathlib import Path

from services.data_service import PROJECT_ROOT, circuit_identity_key, track_asset_for_event


def test_archive_reference_repair_is_safe_and_idempotent(tmp_path):
    import sqlite3
    from scripts.repair_archive_references import repair

    db = tmp_path / "archive.sqlite"
    conn = sqlite3.connect(db)
    conn.executescript("""
      CREATE TABLE events(event_id TEXT PRIMARY KEY);
      CREATE TABLE event_aliases(event_id TEXT,provider TEXT,provider_event_id TEXT,alias TEXT);
      CREATE TABLE event_merge_archive(archive_id INTEGER PRIMARY KEY,table_name TEXT,old_event_id TEXT,canonical_event_id TEXT,row_json TEXT);
      INSERT INTO events VALUES('2026-16');
      INSERT INTO event_aliases VALUES('2026-16','legacy-import','old-id','Prior Grand Prix Name');
      INSERT INTO event_merge_archive VALUES(1,'event_drivers','old-id','intermediate-id','{"driver":"VER"}');
    """)
    conn.commit(); conn.close()
    preview = repair(db)
    assert len(preview["corrections"]) == 1
    assert not preview["unresolved_or_ambiguous"]
    applied = repair(db, apply=True, backup_path=tmp_path / "backup.sqlite")
    assert applied["updated_count"] == 1
    assert applied["integrity_check"] == "ok"
    assert applied["canonical_references_missing"] == 0
    assert applied["row_json_sha256_before"] == applied["row_json_sha256_after"]
    repeated = repair(db)
    assert repeated["corrections"] == []
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT canonical_event_id,row_json FROM event_merge_archive").fetchone() == ("2026-16", '{"driver":"VER"}')
    conn.close()


def test_circuit_aliases_share_one_identity_and_verified_local_images_exist():
    assert circuit_identity_key("Marina Bay") == circuit_identity_key("Singapore") == circuit_identity_key("Marina Bay Street Circuit")
    assert circuit_identity_key("São Paulo") == circuit_identity_key("Sao Paulo") == circuit_identity_key("Interlagos")
    result = track_asset_for_event("Sakhir", 2025)
    assert result["official_local_url"] == "/static/tracks/official/bahrain.webp"
    assert (PROJECT_ROOT / "static" / result["official_local_url"].removeprefix("/static/")).is_file()


def test_unknown_circuit_has_explicit_unavailable_state_and_report_counts_unique_assets():
    assert track_asset_for_event("Imaginary Raceway", 2026)["status"] == "UNAVAILABLE"
    report = json.loads((PROJECT_ROOT / "circuit-asset-coverage.json").read_text(encoding="utf-8"))
    assert report["unique_circuit_count"] < report["display_label_count"]
    assert report["verified_official_local_asset_count"] > 0
    assert all("canonical_circuit_id" in item and "external_source_status" in item for item in report["circuits"])


def test_postgres_migration_dry_run_is_offline_and_apply_is_gated():
    env = os.environ.copy(); env.pop("DATABASE_URL", None)
    dry = subprocess.run([sys.executable, "-m", "scripts.migrate_postgres"], cwd=PROJECT_ROOT,
                         env=env, capture_output=True, text=True, check=True)
    assert "DRY RUN (offline)" in dry.stdout
    blocked = subprocess.run([sys.executable, "-m", "scripts.migrate_postgres", "--apply"], cwd=PROJECT_ROOT,
                             env=env, capture_output=True, text=True)
    assert blocked.returncode != 0
    assert "No database was contacted" in blocked.stderr


def test_prediction_and_strategy_sources_and_primary_models_remain_byte_identical():
    expected_sha256 = {
        "strategy_engine.py": "23eae54677897948324113be379e1b66a261cfb468e76e218600364cfe6846ac",
        "strategy_simulator.py": "eb35fedc1a62ccab2df080fcdba82d15e3a49068514cbeada884968e556dd3dd",
        "pit_stop_prediction_model.py": "8c3341e9d9f3540cb3972a8111aef557aeba826581388180ff3308b45ee5acce",
        "strategy_model.py": "304b36b4c94af4d755b770c96ec84d777144edff1a5561a08a275efb299d263f",
        "models/lap_time_model.pkl": "283105c9b57e5f73acfd684407728ab15f10c22c9c753714602e0703aa3462bc",
        "models/pit_stop_model.pkl": "c6d3537223de0992b87d1960d04919c35080cd995739cc23342b3d92b1ba0532",
    }
    for relative, expected in expected_sha256.items():
        actual = hashlib.sha256((PROJECT_ROOT / relative).read_bytes()).hexdigest()
        assert actual == expected, f"Protected prediction/model file changed: {relative}"
