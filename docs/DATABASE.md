# Database and migrations

## SQLite and PostgreSQL

SQLite remains the default for local development. By default it uses `database/f1_strategy.db`; set `F1_DATABASE_PATH` to select a local or test database. Back up the database before running imports or schema upgrades.

The shared schema includes events, detailed and provider lap observations, event participants, driver/team registries, season rosters, results, qualifying, pit stops, weather, ingestion runs, sync jobs, model registry, predictions, comparisons, feature cache and cutoff fingerprints. Startup uses additive `CREATE TABLE IF NOT EXISTS` and `ALTER TABLE ... ADD COLUMN` operations, then applies ordered `database/migrations/NNN_*.sql` files and records versions in `schema_migrations`. Existing records and local Random Forest artifacts are not rewritten. Migrations are forward-only and additive; recovery means restoring a pre-upgrade database backup rather than running a down migration.

Set `DATABASE_URL` to a PostgreSQL URL to select PostgreSQL. `postgres://` Render URLs are normalized to `postgresql://`; runtime packages are in `requirements-runtime.txt`. The compatibility adapter retains the existing Flask/service layout and translates the current qmark SQL and common SQLite `INSERT OR IGNORE/REPLACE` patterns. SQLite remains the test/default path. This adapter is newly introduced and must receive an integration pass against a real disposable PostgreSQL database before being treated as production certified; no PostgreSQL server or driver package was available in this workspace.

To copy a local database additively, set the target `DATABASE_URL` and run:

```powershell
python -m scripts.export_sqlite_to_postgres --sqlite database/f1_strategy.db
```

The source is opened read-only. Target tables are initialized first and inserts use `ON CONFLICT DO NOTHING`, so existing target keys are preserved. Review the row-count report and back up both databases first. This is a copy, not a destructive cutover. It does not delete or change the user's SQLite file.

## Coverage and missing data

`GET /api/data-coverage?season=YYYY` returns an event-by-event matrix for the currently tracked data dimensions. `python -m scripts.backfill_historical --coverage` reports which normalized historical fields are actually populated by season; an import engine is not evidence that a complete archive has been downloaded.

## Migration safety

Back up before upgrades. Schema setup runs on app initialization; inspect `SELECT version,name,applied_at_utc FROM schema_migrations ORDER BY version` afterwards. `python scripts/import_data.py` refreshes the local project snapshot; it is not a schema migration. For PostgreSQL, run `python -m scripts.export_sqlite_to_postgres --sqlite <backup.sqlite>` with `DATABASE_URL` pointed at the target. Do not point migration tools at the only local copy. PostgreSQL verification requires a disposable server; set `F1_TEST_POSTGRES_URL` to enable optional schema, row, transaction and rollback checks. No PostgreSQL server was available for this run.
