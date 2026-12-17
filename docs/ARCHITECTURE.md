# Architecture and implementation boundaries

## Current request path

```text
Flask routes (app.py)
  ├─ services/data_service.py ─ services/database.py ─ SQLite
  ├─ services/prediction_service.py ─ cutoff-safe event artifact
  │    └─ pre_race_analysis.py ─ Random Forest artifacts + strategy engine/simulator
  ├─ services/weather_service.py ─ Open-Meteo cache/provider
  └─ services/analytics/data_coverage.py ─ observed SQLite rows

Separate synchronization processes:
scripts.sync_all → startup_sync → calendar_import / FastF1 race importer
                → services/ingestion/ledger → SQLite operation records
scripts.backfill_historical → services/historical_ingestion → Jolpica results/qualifying/laps/pit stops
app.py prediction success → services/analytics/prediction_accuracy → predictions table
scripts.evaluate_models → services/model_registry → model registry metadata
```

The existing Flask API, plain JavaScript dashboard, prediction pipeline, Random Forest artifacts, simulator and SQLite repositories remain the application core. External synchronization is invoked separately from the web worker; Gunicorn requests do not start a scheduled background thread.

## Provider and ingestion behavior

`jolpica_f1.py` is the existing Jolpica adapter. It uses bounded pagination, persistent local JSON response caching, a conservative request interval, retries for throttling/transient failures, and raises if a page ends before the provider's advertised total. `calendar_import.py` records calendar refreshes. `historical_import.py` records selected historical circuit backfills. Provider data that is absent remains absent.

The ingestion ledger records provider, data type, season/event scope, start/end timestamps, retrieved/inserted/updated/failed counts, retries, state, and a bounded error summary. The sync-job table provides a unique job key, one active lease, completion idempotency, and stale-lease recovery. Historical backfills are resumable per event, idempotent and report field coverage. Read-only status is exposed at `/api/ingestion/status` and `/api/providers/status`; provider status summarizes the last recorded ingestion and does not claim a successful live probe.

## Current database boundary

SQLite remains the default. `DATABASE_URL` selects PostgreSQL through a qmark/row compatibility adapter, additive schema initialization, and SQLAlchemy-backed dataframe reads. `scripts.export_sqlite_to_postgres` copies a SQLite snapshot to an initialized target without modifying the source or replacing existing keys. PostgreSQL mode has SQL translation unit tests but lacks a live server integration test in this workspace; perform schema, transaction rollback and full service-suite verification before production use.

## Deliberately unimplemented modules

Live in-session data remains unavailable without an authenticated external recorder; the API accepts a normalized snapshot contract, marks stale snapshots and suppresses stale values. Historical FastF1 data is never reused as live. Cutoff bundle artifacts are registry-backed for checksum, schema and fingerprint validation; champion promotion remains explicit and requires temporal validation. Offline worker commands can refresh upcoming event bundles without training during Flask requests. Prediction accuracy and season-level backtesting compare only imported observations and retain strict event cutoffs. Circuit layouts are event-keyed when FastF1 geometry has been imported; bundled SVGs are illustrative references within declared eras. See [IMPLEMENTATION_STATUS.md](../IMPLEMENTATION_STATUS.md) for exact status.
