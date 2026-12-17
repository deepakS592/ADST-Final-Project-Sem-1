# Season driver roster registry

The season-level driver registry is stored in `data/season_driver_rosters.csv`.

## Why this is separate from event entries

A published season lineup confirms the drivers contracted/announced for a season. It does **not** necessarily confirm that a driver has been nominated to start a specific Grand Prix. The application therefore keeps these concepts separate:

- `lineup_status=confirmed` with `entry_scope=season_lineup`: source-backed season seat.
- `event_entry_status=not_separately_published`: no event-specific starting entry has been loaded.
- `event_drivers` database rows: observed/source-backed participation for a particular event.
- Exploratory historical candidates: old driver profiles and never represented as confirmed entries.

Historical race dropdowns continue to use the selected event's observed participants. The season registry is used only for a future/current event where there are no event-specific participant records.

## CSV fields

- `season`: season year.
- `driver_code`: source timing code, or a documented internal alias if no timing code is available yet.
- `driver_name`, `team`: season roster identity.
- `driver_number`: last known number when available. The `driver_number_source` field records whether it came from timing observations; do not assume an old observed number is a separately announced number for a future year.
- `lineup_status`: use `confirmed` only when a reliable source confirms the season seat.
- `entry_scope`: currently `season_lineup`.
- `driver_code_source`, `driver_number_source`: provenance for identity fields.
- `source_name`, `source_url`, `source_published_at`: source attribution.
- `verified_at`: date this registry row was checked.
- `event_entry_status`: must not imply an event-specific nomination unless one is sourced.

## Updating a future season

1. Check an authoritative team/F1/FIA source. Do not infer a confirmed seat from rumours or a prior season's driver.
2. Record the publication date, verification date, source URL, and team.
3. Add one row per confirmed season seat.
4. Use a valid timing code only when supported by the imported data/provider. If the code is not available yet, use a clearly documented project-internal alias and leave the number blank rather than inventing one.
5. Keep event-specific participant rows separate. Once an authoritative event-entry list or observed event participation is available, ingest it into the event-scoped participant store.
6. Confirm prediction eligibility separately. A confirmed season seat does not create training history: the API disables prediction if no pre-cutoff F1 lap history is available.

## 2027 source snapshot

The 2027 grid in this registry was checked against Formula1.com’s full-grid report published 26 November 2026. The source confirms the season lineup, not the Bahrain Grand Prix's individual starting list:

https://www.formula1.com/en/latest/article/2027-f1-line-ups-confirmed-in-full-who-is-on-the-grid-for-next-season.4CSw0BzYUotJ459iJ8jEGX

The registry is a verified source snapshot, not a substitute for an automated source-ingestion workflow. Refresh and verify it when new official announcements are published.
