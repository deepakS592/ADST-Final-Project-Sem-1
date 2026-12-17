# Operations

## Local development

1. Install Python 3.11+ and project dependencies: `python -m pip install -r requirements.txt`.
2. Copy `.env.example` to `.env` if using non-default SQLite location or timezone. The app does not currently load `.env` automatically; export the variables in the shell or configure them in the process environment.
3. Run `python app.py` for the Flask dashboard.
4. Run a separate sync process when desired: `python -m scripts.sync_all`.

The sync command writes a durable job record with a UTC-day idempotency key. `--force` creates a second one-off key for the day. `--backfill-circuit-history` may make many outbound requests and should be run deliberately. Calendar and historical imports record detailed ingestion rows available at `/api/ingestion/status`.

## Scheduling

Do not run recurring sync logic in each Gunicorn worker. `scripts.worker` is the independent, one-shot scheduler entry point; it records claims/results in the sync ledger and delegates to the existing offline jobs. Example local/Render Cron commands:

```text
python -m scripts.worker sync
python -m scripts.worker backfill --season 2026
python -m scripts.worker evaluate
python -m scripts.worker train
python -m scripts.worker weather --event-id <event-id>
python -m scripts.worker circuit --event-id <completed-event-id>
```

Schedule calendar/recent sync daily, evaluation after completed-race imports, and bounded backfill only at an operator-selected cadence. `train` builds missing cutoff-safe bundles for upcoming events outside Flask; it does not replace or promote a champion. Weather and geometry refreshes require an explicit event ID. Circuit geometry requires FastF1 access and is supported for 2018+ completed sessions. The worker's default backfill is deliberately bounded to five events; specify a season to target a particular year. `--force` creates a unique retry key. Configure jobs as independent Render Cron Jobs; do not provision paid resources automatically.

The Render web command remains compatible with `gunicorn --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 120 app:app`. Set `DATABASE_URL` to PostgreSQL for hosted database selection. The app applies additive schema migrations at initialization; take a database backup first and verify `schema_migrations` after startup. For a disposable staging setup, use a temporary service with no durable-data expectations and a small backfill (`--season YEAR --limit 1`). A Cron Job has its own filesystem: store shared state in PostgreSQL and persist model artifacts in a shared durable object store or explicitly synchronized volume before relying on bundles across services. Do not assume the web service and Cron Job share local model files. Review current Render plan limitations before configuring. [Render Cron Job docs](https://render.com/docs/cronjobs)

## Persistence and free hosting

Render Free web services have ephemeral filesystems: local SQLite changes are lost after restart, redeploy, or spin-down. Free Render Postgres currently expires after 30 days. Free web services can sleep after inactivity. A Render persistent disk requires a paid supported service; the disk is service-local and does not make a Cron Job share its files. Do not treat local SQLite on Render Free as durable storage. [Render free limitations](https://render.com/docs/free), [persistent disks](https://render.com/docs/disks)

For durable production state, configure a separately managed persistent PostgreSQL database, back it up, and use `python -m scripts.export_sqlite_to_postgres --sqlite <backup.sqlite>` for a read-only-source additive copy. Confirm row counts and restore from a backup in staging before any cutover. Migrations are forward-only and additive; recovery is by restoring the pre-migration PostgreSQL backup or SQLite file, not by deleting user tables or hand-editing migration history. The PostgreSQL adapter has compatibility tests but no reachable PostgreSQL server integration was available in this environment, so production readiness requires running the optional integration test against a disposable PostgreSQL database. Render Free web storage is ephemeral; Render Free Postgres expires after 30 days; free web services can sleep. No paid resources were provisioned.

## Historical backfill and model registry

```powershell
python -m scripts.backfill_historical --start-year 2006 --end-year LATEST --dry-run
python -m scripts.backfill_historical --season 2025 --limit 1
python -m scripts.backfill_historical --coverage
python -m scripts.evaluate_predictions
python -m scripts.evaluate_models --list
```

Backfills are event-by-event and resumable. Avoid running the entire historical archive without reviewing request budgets and source terms. For an actual FastF1 geometry trace, use `python -m scripts.update_circuit_geometry <event-id>` for one completed 2018+ session, or `python -m scripts.update_circuit_geometry --season 2026` to populate all completed events in that season. The selected event displays its own trace when available; otherwise it may display the latest earlier GPS trace from the same circuit and labels it as a historical reference, not an exact event layout. FastF1-derived geometry records attribution and a redistribution-rights review note.

Historical backtests require an offline model bundle for the selected race's strict pre-race cutoff. Build one on demand before running a single race:

```powershell
python scripts/train_model.py --asof-event <event-id>
```

For a complete season backtest, prepare all completed-race bundles once:

```powershell
python scripts/train_model.py --asof-season 2026
```

This training is deliberately performed outside Flask requests so a button click does not block a web worker while fitting models. The builder excludes all rows from the target event and earlier-than-cutoff data only. The season command can take a while and should be run on a machine with sufficient memory; it reports per-event failures rather than silently skipping them. Live timing requires a separately authenticated recorder; it can publish a normalized JSON snapshot via `F1_LIVE_TIMING_SNAPSHOT` with a timezone-aware `timestamp_utc`, `session`, `session_status`, `drivers`, `weather`, and `race_control`. Snapshots older than `F1_LIVE_STALE_SECONDS` (default 90) have live values suppressed. FastF1's own live recorder stores data for later processing, and current upstream authentication requirements may require F1TV credentials. Register/promote challenger models only with a held-out temporal evaluation (`evaluation_status: TEMPORAL_VALIDATED`, positive `evaluation_samples`); promotion also checks artifact integrity and feature-schema equality. No automatic champion promotion occurs.

## Database copy

Set `DATABASE_URL` for the PostgreSQL target, install `requirements-runtime.txt`, and run `python -m scripts.export_sqlite_to_postgres --sqlite <read-only-source.sqlite>`. The command initializes the target schema and preserves existing destination keys. It does not remove local SQLite data. Use backups and test the imported application against a disposable target before cutover.

## Environment variables

See `.env.example`. No provider API key is required for the current public endpoint paths. Do not place credentials in source control. The web application currently exposes no authenticated administrative historical-download endpoint; expensive imports are command-line-only.

## Simple season and automatic data rules

- The season selector shows the active season plus its six preceding seasons (seven seasons total). For example, 2021–2027 while 2027 is active, then 2022–2028 when 2028 becomes active. Older records remain in SQLite and are still eligible for historical model features.
- Circuit-specific pre-race analysis uses the five most recent completed races at the selected circuit before the event cutoff. The model's historical training snapshot continues to use all eligible pre-cutoff lap records; the five-race limit applies to the circuit comparison panel and its circuit-specific sample.
- Driver choices are restricted to observed participants in completed races and source-backed confirmed season lineups for future races. Exploratory historical driver profiles are disabled.
- The app refreshes the calendar and newly completed race data automatically at launch and every 12 hours by default. `F1_AUTO_SYNC_HOURS` changes the interval; `F1_STARTUP_SYNC=0` disables it. A SQLite sync-job lease prevents simultaneous workers from duplicating the same refresh.
- The dashboard checks the selected upcoming/current race's weather every 15 minutes while open (the provider cache limits network refreshes to roughly every 30 minutes). It uses an event-date forecast when the provider makes one available; before then, stored historical weather at that circuit is used as a clearly labeled planning prior. It switches to the live forecast on a later refresh automatically.
- Recent completed races from 2018 onward are progressively backfilled with FastF1 GPS circuit layouts during automatic synchronization. A prior event's layout may be shown as a historical reference; it is not labeled as the exact layout for another year.

## Final targeted fixes

For Render, create a separate Cron Job from the same repository and branch as the web service. Use command `python -m scripts.worker sync`, schedule `15 6 * * *`, timezone UTC, and copy the web service's same durable `DATABASE_URL` secret (PostgreSQL) into the Cron Job. Do not point the Cron Job at a separate local SQLite file: its filesystem is separate. If using this Cron Job, set `F1_STARTUP_SYNC=0` on the web service to avoid overlapping startup/12-hour background refreshes. The Cron Job is not active until it is created in the Render dashboard.

Event IDs are `season-round`; display-name variations no longer create separate identities. Run `python -m scripts.repair_duplicate_events --database database/f1_strategy.db` to back up and merge confirmed duplicate SQLite events. The repair merges only matching season, round, date, and normalized circuit; ambiguous groups remain untouched. Conflicting linked rows are preserved in `event_merge_archive`, and original display/provider names are preserved in `event_aliases`.

Run `python -m scripts.circuit_asset_coverage --output circuit-asset-coverage.json` to report event circuits, local assets, stored event geometry, and official external map references. External URL presence is not treated as proof that an image loads. When an image request fails, the frontend tries a same-era bundled SVG or actual stored GPS geometry and otherwise displays the unavailable state.
