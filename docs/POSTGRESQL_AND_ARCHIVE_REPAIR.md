# Database repair and PostgreSQL rollout

## SQLite archive reference repair

The release database has been backed up before the archive-reference repair. The included command is dry-run by default and only changes `event_merge_archive.canonical_event_id` when exactly one extant `legacy-import` alias resolves the archived `old_event_id`. It never edits `row_json`, observations, aliases, or event rows.

From the project root, preview a database:

```powershell
python -m scripts.repair_archive_references --database database/f1_strategy.db
```

To apply, create/choose a separate backup path and type the required confirmation:

```powershell
python -m scripts.repair_archive_references --database database/f1_strategy.db --apply --confirm "REPAIR ARCHIVE REFERENCES" --backup database/f1_strategy.pre-archive-repair.sqlite
```

The command makes an online SQLite backup, runs the updates in a transaction, and checks archive count, archived JSON digest, SQLite integrity, foreign keys and canonical event references. If verification fails, restore the backup with the application stopped. Keep the backup outside the release ZIP.

## PostgreSQL deployment migration

The operator-run migration is in `database/postgres_migrations/001_canonical_event_identity.sql`; it is intentionally outside `database/migrations/`, so Flask startup does not execute it. It adds alias/archive tables and indexes plus a unique `(season, round)` event identity index. Existing event and observation rows are not rewritten. `scripts/migrate_postgres.py` defaults to an offline dry-run, has a read-only preflight mode, and requires the exact confirmation phrase before application.

1. Take a provider-native PostgreSQL backup and test its restore procedure.
2. Set `DATABASE_URL` to the intended PostgreSQL database only in the operator shell.
3. Run `python -m scripts.migrate_postgres --validate` and review the result.
4. Review `python -m scripts.migrate_postgres` output.
5. Apply with `python -m scripts.migrate_postgres --apply --confirm "APPLY F1 PITWALL POSTGRES MIGRATION 001"`.
6. Confirm the command reports the alias/archive foreign keys and unique season/round index.

The migration preflight refuses duplicate season/round rows and orphan aliases. A failed transaction rolls back. For recovery after a committed migration, restore the provider-native backup; the additive tables/indexes can also be dropped only after confirming no dependent production rows were added. Do not run the SQLite repair command against PostgreSQL.

No PostgreSQL service was configured in the release workspace, so this migration was not applied or database-tested here. The offline dry-run and safety gating are covered by automated tests.
