# Historical coverage

## Provider scope

FastF1 documents detailed timing, session information, position and telemetry from 2018 onward, while schedules and results may extend to 1950 through its historical source. Jolpica provides an Ergast-compatible F1 API; the current project fetches selected lap and pit-stop records rather than running a full normalized historical backfill. Pit-stop source coverage begins in 2011 in the existing importer. Refer to [FastF1 data availability](https://github.com/theOehrly/Fast-F1/blob/main/docs/data_reference/index.rst) and [Jolpica's current API schema](https://api.jolpi.ca/docs/).

## Live project coverage

The supplied local data snapshot and `database/f1_strategy.db` are the current operational history. Older circuit-only records are isolated from driver model history. Exact season/event counts should be obtained from `GET /api/data-coverage?season=YYYY`, which reports the stored database rather than assuming every scheduled race has a result.

The coverage matrix contains schedule, source-backed entries, lap records, pit-stop records, known tyre-compound records, weather observations, race results and qualifying results. The resumable Jolpica importer has dedicated result and qualifying storage and records available driver/constructor standings; these are not yet populated for every season. FastF1 remains the detailed timing source for recent completed sessions, while race-weather observations depend on separate historical refresh availability. Empty cells do not imply that an upstream provider was queried successfully and returned none; inspect ingestion status separately.

## Backfill limitations

`python -m scripts.backfill_historical` provides a resumable event-by-event Jolpica import from 2006 through a selected/latest season. No full archive download was performed for this implementation, and FastF1 detailed timing/weather enrichment is not a full 2006-to-current import. Do not interpret an available importer or a scheduled-race count as full-season driver, constructor, qualifying, result, tyre or weather coverage.
# Historical backfill engine

`python -m scripts.backfill_historical --start-year 2006 --end-year LATEST --dry-run` enumerates a planned set of Jolpica events without importing them. Use `--season YEAR`, `--event ROUND`, and `--limit N` for bounded runs. `--resume` is enabled by default; fully successful event imports are skipped, while partial/failed events are retried so newly available fields can be recovered. `--no-resume` is available for deliberate re-imports (upserts preserve existing valid data). Progress and per-event outcomes are written to `ingestion_runs` and printed as JSON.

The importer stores available Jolpica race results, qualifying, driver and constructor identities, season affiliation and event participants, lap time observations, and pit stops in separate normalized tables. The importer leaves absent values NULL and does not fabricate tyre compound/age, weather, telemetry, official entries, or qualifying sessions. Historical Jolpica lap and pit-stop coverage varies by year and event; no full archive has been downloaded by this change. The API documentation lists supported endpoint families and shared offset pagination: https://github.com/jolpica/jolpica-f1/blob/main/docs/README.md.

Use `python -m scripts.backfill_historical --coverage` after imports for populated counts by season and field. Coverage reports describe local database state, not provider completeness.

