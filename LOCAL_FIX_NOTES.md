# Local repair update — 16 Dec 2026

## Changes
- Added `scripts/repair_local_data.py` to backfill the complete Jolpica season calendar (1950 through the next season) and then run the existing completed-race FastF1 sync for missing recent races.
- The archive calendar remains separate from race-lap observations. Pre-2019 seasons are selectable as historical calendar context, but actual tyre-stint strategy is only shown when real lap observations exist.
- 2026 missing completed races are now clearly identified in the driver panel instead of being presented as a generic missing entry list. Run the repair command to fetch those sessions where FastF1 has them.
- 2027 pre-race prediction remains enabled where the confirmed season roster, historical driver data, race distance, and cutoff-safe model bundle are present. A direct local service-level prediction smoke test succeeded for the 2027 Bahrain opener.
- FastF1 track geometry now includes a telemetry-derived lap-length estimate and turn count. The optional map backfill can create missing GPS traces and reuse the latest earlier trace as a clearly labelled historical reference.
- Operational cards now flow below the circuit analysis in a responsive full-width grid, removing the tall right-rail / empty-left-column layout gap.
- Cache-busting version updated for the CSS and JavaScript bundle.

## Local commands

```powershell
python -m pip install -r requirements-runtime.txt
python -m scripts.repair_local_data
python app.py
```

Optional (many FastF1 requests; run after the calendar/race sync):

```powershell
python -m scripts.repair_local_data --skip-race-sync --maps
```

## Source limitations
- Jolpica provides the full championship calendar and race metadata archive.
- The bundled tyre/lap dataset has 2019–2025 coverage and partial 2026 coverage. The local repair command attempts to fetch missing completed 2026 sessions; upstream availability and FastF1 session completeness determine what can be filled.
- Actual tyre strategy requires actual race-lap/compound observations. Calendar/results metadata alone cannot reconstruct tyre stints.
- FastF1 GPS track traces are supported from 2018 onward. Older seasons can still have calendar context, but not FastF1-derived position maps.
- Weather forecasts are horizon-limited; a 2027 race many months away will not have a forecast yet. Historical weather is fetched from the archive when available.

## Verification
- Python compilation passed for the edited Python modules and new repair script.
- JavaScript syntax check passed.
- 20 focused tests passed, including the new archive-calendar, telemetry track-details, and layout-flow tests.
- Four Flask integration tests could not run in this build container because Flask is not installed and package installation is network-blocked. The user should install the pinned project requirements before local browser verification.
