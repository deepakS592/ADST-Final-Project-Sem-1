
# F1 Pit Stop Strategy System

A Flask application for exploring Formula 1 tyre and pit-stop strategies. It combines the project's real historical lap data, circuit-level tyre profiles, pit-transition history, available weather, and its leak-aware Random Forest models. SQLite is the application database. The browser interface is served by Flask templates and plain JavaScript; Streamlit is not used.

The application is strategy support, not a race-control simulator. Its recommendation is an estimate, and confidence is a data-support score rather than a win probability.

## What the project includes

- Real FastF1 race-lap observations from the supplied 2019–2026 snapshot, plus targeted historical lap times and pit stops for circuits that need older race history. Older-source rows are kept in circuit-analysis tables, separate from model training and driver history. Completed-race driver lists come from observed event laps. Upcoming schedule entries contain metadata only and never imply event entrants. The captured 2026 season is partial.
- Historical event, driver, team, circuit, lap, tyre, pit-transition, weather, data-quality and prediction-weather-snapshot tables in SQLite.
- The preserved Random Forest lap-time regressor, next-tyre classifier, tyre degradation analysis and physically constrained strategy simulator.
- A pre-race prediction flow that excludes the selected event and all rows on or after its conservative UTC event-date cutoff from model training.
- Historical track context, pit-lap patterns, compound performance, current weather and event-date forecast when Open-Meteo can provide them.
- A race-weekend dashboard that automatically selects the current or next scheduled event and lets users choose any imported event (completed, current or upcoming) in any imported season. Track analysis loads before driver selection; the separate historical workflow remains for backtesting.
- Local circuit SVGs for supported circuits, a driver card with source-backed racing number/team details, six-race circuit coverage, compound pace/degradation, pit-window distributions and historical strategy sequences.
- Offline-built, cutoff-safe event bundles containing fitted models and circuit/tyre/strategy summaries; live predictions use only the selected driver's prior laps plus that bundle. Repeat predictions and compatible aggregates are cached.
- Data import/update, model training, weather refresh and backtest commands.

## Platform upgrade status

Phase 0 prediction validation and the current season-driver roster are already part of this branch. The incremental platform foundation adds a durable ingestion ledger, idempotent one-shot sync job claims, a Jolpica response cache with retry/backoff and pagination completeness checks, and a season/event data-coverage API. It keeps the existing Flask, SQLite, Random Forest and strategy-engine paths.

The new coverage endpoint is `GET /api/data-coverage?season=2026`; provider and job history is available at `GET /api/ingestion/status`, and last recorded provider ingestion outcomes at `GET /api/providers/status`. These endpoints report stored records and last runs, not a promise that an upstream provider is currently healthy. Race results and qualifying results are still not stored in dedicated tables.

Synchronization is run outside the web process:

```powershell
python -m scripts.sync_all
```

The default job key is one run per UTC day; a successful key cannot be claimed twice. Use `--force` for a one-off additional run, or `--backfill-circuit-history` for the more request-intensive historical circuit enrichment. Configure Windows Task Scheduler, a local cron, or an independently configured Render Cron Job to invoke the command. Do not enable work in every Gunicorn worker. The web service no longer starts a background sync thread on app construction.

SQLite remains the local default; `DATABASE_URL` routes PostgreSQL connections through the compatibility adapter, and ordered additive migration files are applied at schema initialization. PostgreSQL has not been integration-tested against a live disposable server in this environment. A resumable Jolpica historical importer stores available event schedules, identities, results, qualifying, lap/pit records and standings, but the 2006-to-latest archive has not been downloaded and field coverage varies. Event-specific FastF1 circuit geometry can be refreshed for one completed 2018+ event; live session data remains unavailable without an authenticated external recorder. Cutoff bundle artifacts are registered and validated by checksum, feature schema and fingerprint. Season/full-field backtesting and observed-outcome accuracy summaries are integrated. See [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) for exact scope and [docs/OPERATIONS.md](docs/OPERATIONS.md) for hosting limits.

---

## 📸 Project Screenshots

### Main Dashboard
<img src="f1-dashboard.png" width="100%" alt="F1 Pitwall Dashboard">

### Track Analysis
<img src="f1-track-analysis.png" width="100%" alt="F1 Track Analysis">

### Pit Stop Strategy Recommendation
<img src="f1-strategy-recommendation.png" width="100%" alt="Pit Stop Strategy Recommendation">

### Strategy Comparison and Analysis
<img src="f1-strategy-details.png" width="100%" alt="Strategy Comparison">

## Installation and startup

Python 3.11 or newer is required for the pinned scikit-learn version used by the included fitted artifacts. From the project root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python scripts/import_data.py
python scripts/train_model.py --asof-upcoming
python app.py
```

Open `http://127.0.0.1:5000`. The app initializes the schema and performs the local CSV bootstrap on first start when the database is empty. `run_dashboard.bat` is a Windows launcher for the same Flask application. To refresh schedules and recently completed race data, run `python -m scripts.sync_all` as a separate command/process; Flask/Gunicorn startup does not initiate background synchronization.

The season selector includes every calendar season present in SQLite. The dashboard keeps the in-progress season primary while a later official calendar is selectable as a **PRE-SEASON** preview. Once the final scheduled race date passes in the configured `F1_APP_TIMEZONE`, focus advances to the next published season. Calendar rows without laps are labeled as calendar data; they do not count as race observations.

## Architecture

```text
FastF1 / supplied historical CSVs
              ↓
     cleaning and features
              ↓
        SQLite database
              ↓
 track / tyre / pit / weather history
              ↓
 cutoff-safe ML feature creation
              ↓
 Random Forest + strategy simulator
              ↓
 Flask JSON API → HTML / CSS / JavaScript
```

The included `data/processed/all_seasons_laps_clean.csv` is the preferred first-import source; `data/raw/f1_laps_2019_2026.csv` is the fallback. Targeted pre-2019 circuit history is stored in `data/raw/historical_circuit_laps.csv` and `data/raw/historical_circuit_pit_stops.csv`. The original preparation, training, download and strategy-engine modules are retained. The saved model files are kept in `models/`.

## Machine-learning method

The existing project contains two scikit-learn Random Forest pipelines:

1. **Lap-time regression.** Predicts lap time from season, event/circuit, driver/team, tyre compound, tyre life, lap number and race progress. The strategy simulator uses the result for each candidate stint lap and blends in measured tyre profiles when available.
2. **Next-tyre classification.** Predicts the next observed compound at a pit transition from the event, driver/team, previous tyre and age, current lap and race progress. It supports candidate scoring; inventory and weather feasibility checks remain hard constraints.

Categorical features are one-hot encoded with unknown-category support. Validation holds out the latest season when multiple seasons are available; otherwise it uses grouped race/stint holdouts. The included full-snapshot temporal holdout is 2025: lap-time MAE **7.10 s**, RMSE **10.50 s**, R² **0.388**; next-tyre accuracy **0.570**, versus a 0.427 most-common-tyre baseline. These metrics describe that historical holdout only. They do not guarantee future prediction accuracy. The complete metrics are in `data/processed/model_metrics.json`.

**Live pre-race prediction uses pre-trained cutoff-safe artifacts and does not train models during a user prediction request.** The endpoint loads a bundle keyed by event, conservative UTC cutoff, and SQLite import version. It then queries only the selected driver's prior laps and reads precomputed circuit/tyre/strategy summaries. A missing or stale bundle returns a clear service error with the offline build command; it never falls back to training. The selected event and all same-date laps are excluded from training. A date-only timing source means the whole event date is excluded. The automatically selected current/next race is based on the supplied calendar and configured planning timezone (`F1_APP_TIMEZONE`, default `Asia/Kolkata`); current race weekends run from Friday through Sunday.

The race distance comes from event metadata in the supplied calendar or observed race data. Most F1 race distances are set before race day; an event shortened by an incident can make the stored distance an imperfect proxy. Track-level analysis does not require a driver. Driver-specific prediction uses only a source-backed participant or an explicitly labelled historical candidate with prior history; future grid entries are never inferred.

## SQLite database

The database is `database/f1_strategy.db`. `database/schema.sql` defines its tables and indexes. `services/data_service.py` imports the supplied real data and builds dynamic event and participant rows. Prediction queries read laps from SQLite, and unknown user input is parameterized or validated before database access.

Important tables include `events`, model-input `laps`, circuit-only `circuit_history_laps` and `circuit_history_pit_stops`, `event_drivers`, `pit_transitions`, `tyre_performance`, `tyre_degradation`, `weather_observations`, `weather_snapshots`, `data_quality_issues` and `app_metadata`.

The import records observed data-quality counts; the application does not invent missing lap times, drivers, weather, races or compounds. Use the Data quality control in the page or `GET /api/quality` to inspect imported coverage.

## Weather

The supplied weather-analysis rows are imported into `weather_observations`. In this snapshot, historical hourly weather is sparse (24 rows for one loaded event); `/api/quality` reports events with no historical weather. For a prediction, the existing weather service requests current conditions and an hourly forecast from Open-Meteo, using event location geocoding when coordinates are not already available. Official, source-ledger upcoming races are available for forecast-backed strategy analysis; their driver choice is a prior-history context and is explicitly marked unconfirmed. Requests are cached and failures return an explicit unavailable/fallback result. Historical archive rows can be refreshed for an event using the weather command below.

An event-date forecast is available only inside the provider's current forecast horizon (up to 16 days in the existing service). For older completed races, current forecasts cannot be reconstructed; the strategy run records that limitation and falls back to documented assumptions. Network requests use a short timeout, and failed lookups are cached for 90 seconds to keep repeated predictions responsive; the refresh control bypasses that cache. Weather-scenario weights are heuristic, not calibrated probabilities. Historical weather is location-level reanalysis, not track-surface telemetry.

## Strategy and visualization

The simulator ranks feasible two- and three-stint strategies using estimated lap times, circuit compound offsets/degradation blended with recent global F1 history, pit loss, weather adjustment and observed pit-transition support. Circuit-local analysis selects the six most recent completed circuit races strictly before the selected event cutoff, regardless of calendar gaps. If fewer than six exist, every available completed circuit race is used and the page reports the exact count, years, laps, stints, pit transitions, tyre observations and date range. Local values are shrunk toward the recent global profile according to sample size. The selected event and future rows cannot enter its own circuit sample. It applies the source project's compound inventory, stint-age and dry/wet constraints. Inventory quantities and pit loss are documented model assumptions, not official remaining tyre sets for an individual driver. One- and two-stop plans are exhaustively evaluated; for long dry races, three-stop plans use a five-lap coarse search and refine nearby pit laps for plans close to the best score. This bounds the search while keeping the most competitive three-stop plans in the comparison.

The frontend keeps the graphite/red pit-wall visual system and displays imported event-specific FastF1 GPS traces with turn markers when available. Bundled SVG references are labelled illustrative and are restricted to their declared layout era; no map is invented for unavailable historical configurations. The dashboard also surfaces a live-recorder freshness state and an operations Data Center. Existing circuit history, tyre, weather, strategy, driver and model views remain in place. Scenario share is heuristic, and local track statistics stop at the selected event cutoff.

The strategy search builds its per-stint lap-time totals with NumPy arrays rather than calling Python once per lap and candidate. Historical sequence and pit-window support are small, smoothed priors; they can influence ranking without overriding estimated lap time or physical feasibility. The model runs the dominant weather scenario and adds at most one meaningful contingency scenario. Compatible models, tyre profiles, track summaries and repeat event/driver predictions are cached. The prediction API exposes database, model, weather, strategy-generation, simulation and response timings plus cache-hit flags.

### Local prediction timing check

The original 2026 Singapore check with the supplied 179,886 model-input laps took **2.63 seconds** on its first `/api/predict` call after loading event context and **0.41 seconds** on repeat. After adding the six older Sepang races, a fresh local process returned the Sepang event context, then predicted VER in **1.60 seconds** and **0.29 seconds** on repeat (prediction-cache hit; weather disabled). That first prediction measured 315 ms database work, 0.8 ms model lookup and 913 ms strategy simulation. A standalone cold `/api/predict` call without loading the event context first took 3.55 seconds. These are local checks, not hardware-independent response-time guarantees. API timings include `database_ms`, `model_ms`, `weather_ms`, `strategy_generation_ms`, `simulation_ms` and `response_ms`, alongside the original detailed timing names.

## Backtesting

Use the **Compare with actual race strategy** control on any event with suitable driver history. The predictor runs first using the strict pre-race cutoff. Only then does the backtest read the selected event to derive its observed stint-compound sequence and pit laps. The report includes the prediction, actual strategy, pit laps, sequence similarity and cutoff. Historical actual stint data remains separate from model features.



## Data import and update

Rebuild SQLite from the included snapshot without network access:

```powershell
python scripts/import_data.py
```

Fetch available race laps from FastF1, run the existing cleaning/feature pipeline, and import its refreshed outputs:

```powershell
python scripts/update_data.py --seasons 2024-2026
```

Add `--force` to refresh source event sessions even when cached race files exist. FastF1 and Open-Meteo availability determines how much new data can be retrieved. The Flask **Refresh local data** action rebuilds SQLite from the currently included local CSV files; it does not download every race session.

Fill gaps in scheduled circuit history with only the completed race-lap and pit-stop records needed to approach six local races:

```powershell
python scripts/update_historical_circuit_data.py
```

This targeted offline import uses the [Jolpica F1 race calendar](https://github.com/jolpica/jolpica-f1/tree/main/docs/endpoints) to identify missing events, then requests only race laps and pit stops for those events. Lap-time history in this source begins in 1996; pit-stop records begin in 2011. The importer never requests practice or qualifying sessions. Legacy rows are stored separately from model-training laps. The bundled supplemental history has **7 races, 7,490 lap timings and 343 pit stops**, including Sepang 2012–2017 and Singapore 2018. Their compound is `UNKNOWN` and tyre age is blank when the source does not provide tyre telemetry; the app reports zero local tyre observations for Sepang and uses its existing fallback profile.

Refresh published calendar metadata without adding race observations or future driver entries:

```powershell
python scripts/update_calendar.py --seasons 2027
```

The season argument is dynamic and also accepts ranges or comma-separated years. The importer checks FastF1 and Jolpica schedules and saves published events as metadata-only rows, so `/api/seasons` and the season selector can use a newly published season. A past calendar row without downloaded race laps remains calendar-only; it does not become an observation or driver entry. If upstream has not published a calendar, no rows are fabricated; rerun the command after publication.

Refresh weather for one event (get its `event_id` from `/api/events`):

```powershell
python scripts/update_weather.py <event_id>
```

The API endpoints include `/api/next-event` (also available as `/api/focus-event`), `/api/event-context/<event_id>` (race context, track asset or historical GPS reference, six-race circuit analysis, cached weather and matching model-bundle status), `/api/seasons`, `/api/events?season=2027&status=all` (all imported completed/current/upcoming events for the requested season), `/api/drivers?event_id=...`, `/api/predict`, `/api/backtest`, `/api/weather/<event_id>`, `/api/quality` and `/api/model-metrics`. The `available` event filter remains available for clients that specifically need only current/upcoming races.

`event_id` has one canonical form: `{season}-{round:02d}-{sha1(season|round|race)[:10]}`, generated by `services.data_service._event_id` and stored as the SQLite `events.event_id` primary key. Event APIs, browser selections, prediction/backtest requests and model-bundle keys use that persisted ID unchanged. `scripts/train_model.py --asof-event` resolves the exact SQLite key; it does not create aliases or events. Copy the ID returned by the API or read from SQLite rather than reconstructing it.

## Model training and notebook

Train new full-snapshot artifacts from SQLite:

```powershell
python scripts/train_model.py
```

Build the cutoff-safe model and feature bundle for a current, upcoming, or historical event (run this after importing refreshed data, or whenever the live API reports a missing/stale bundle):

```powershell
python scripts/train_model.py --asof-event <event_id>
```

Prepare all scheduled current and upcoming races in one offline pass:

```powershell
python scripts/train_model.py --asof-upcoming
```

Find event IDs with `GET /api/next-event`, `GET /api/events?season=2026`, or in `database/f1_strategy.db`. The command selects the same conservative UTC cutoff used by live prediction. You may supply `--cutoff 2026-10-03T00:00:00Z` for a deliberate as-of rebuild. This is an offline operation; it may fit models and summarize historical laps.

Explore coverage, features and held-out metrics in `notebooks/f1_pit_stop_model.ipynb` using Jupyter Notebook. Run Jupyter from the project root so the notebook can import the project modules.

## Backtest command

```powershell
python scripts/run_backtest.py <event_id> VER
```

Replace the example driver code with a participant returned by the driver selector.

## Historical records and prediction accuracy

Historical imports are explicit and resumable; they do not run during Flask startup. Start with a dry run, then a bounded event sample:

```powershell
python -m scripts.backfill_historical --start-year 2006 --end-year LATEST --dry-run
python -m scripts.backfill_historical --season 2025 --limit 2
python -m scripts.backfill_historical --coverage
python -m scripts.evaluate_predictions
```

The Jolpica-backed importer stores available race results, qualifying, identities, actual result participants, lap observations and pit stops. Missing source fields are left unknown. A local coverage command reports what is actually present. Predictions are stored for future comparison; the Prediction Accuracy dashboard uses completed races only and labels sample sizes. Existing backtesting remains available.

Model artifact inventory and promotion are explicit offline operations. For example, `python -m scripts.evaluate_models --list` reads registry metadata. Register an artifact only after independent temporal evaluation with `--register`; promotion requires a measured metric and cannot pass a worse challenger. The registry does not replace or automatically activate existing Random Forest artifacts.

## Database configuration

Local development uses SQLite. Set `F1_DATABASE_PATH` to use another local/test file. To select PostgreSQL, set `DATABASE_URL` to a PostgreSQL connection URL and install runtime requirements. A Render `postgres://` URL is normalized. Before moving existing data, back up SQLite and use the additive, read-only-source copy tool described in [docs/DATABASE.md](docs/DATABASE.md). PostgreSQL execution and migration require a disposable PostgreSQL integration test before production use; this repository's current verification did not have a PostgreSQL server available.

## Tests

```powershell
python -m pytest -q
```

The test suite covers SQLite setup/import, dynamic event and driver selection, Flask routes and invalid input, weather fallback, visualization data, tyre feasibility, model artifact loading, and temporal cutoff behavior.

## Limitations

- Only calendar events and driver participation present in the supplied/imported data are shown; unavailable upstream sessions and future driver entries are omitted. Season logic is dynamic, but a season with no calendar rows cannot be selected until schedule metadata is imported.
- The supplied FastF1 lap snapshot begins in 2019. Targeted older circuit rows are separately sourced from Jolpica and may include lap times and pit stops without tyre-compound telemetry. No compound, tyre-age, driver-entry or race observation is inferred when the source does not provide it.
- The supplied snapshot has no 2027 calendar rows. `scripts/update_calendar.py` imports future schedule metadata once FastF1 or Jolpica publishes it; a calendar update does not create drivers or lap observations.
- Local circuit SVG coverage is bundled for Sepang and every circuit in the included 2026 current/upcoming calendar, plus several historical circuits. Other circuits show an explicit outline-unavailable placeholder while retaining their historical analysis where data exists. Track length/turn counts are omitted unless the source provides them.
- An event driver without pre-cutoff history cannot receive an ML-based recommendation. A new or refreshed SQLite dataset requires its event's cutoff-safe bundle to be built offline before predictions are enabled.
- Race distances, inventory, tyre-age bounds and pit loss may use documented assumptions or observed metadata.
- Open-Meteo forecast range, geocoding, weather coverage and network availability can limit weather inputs. The app clearly labels missing data.
- Lap-time errors and next-tyre accuracy vary by season, event and driver. Confidence is not a calibrated probability, and recommendations are not guaranteed.
- The model does not have team telemetry, traffic, fuel-load estimates, safety-car forecasts or complete per-driver weekend tyre inventories.
- The historical engine has not been used to download the entire archive. Results/qualifying/lap/pit-stop fields vary by source year; use the reported coverage before analysis.
- Live timing is unavailable unless a supported, permitted live recording/provider setup is configured. Historical FastF1 data is never shown as live data.
- Circuit SVG coverage includes existing stylized local assets, but historical layout identities and authoritative, licensed geometry are incomplete. Unknown or unsupported layouts must remain unavailable.
- Prediction accuracy is early-stage and data-limited. The registry stores checksums and guards explicit promotion, but it is not connected to live bundle selection and does not retrain or auto-promote models.

## Local historical data repair (recommended before testing)

The bundled SQLite snapshot contains complete race-lap observations for 2019–2025 and partial 2026 observations. Earlier seasons are calendar/archive context only unless additional lap data is imported. To restore the full season calendar and fetch missing completed races where FastF1 provides them, run this once from the project root:

```powershell
python -m pip install -r requirements-runtime.txt
python -m scripts.repair_local_data
```

This imports Jolpica calendar metadata for 1950 through the next season, then refreshes missing completed-race lap observations and rebuilds affected future prediction bundles. It does not invent tyre compounds, driver entries, weather, or lap records when a provider has no source data.

To additionally fetch real FastF1 GPS track traces for completed events (can take many requests):

```powershell
python -m scripts.repair_local_data --maps
```

Pre-race prediction is available for 2019–2026 historical training coverage and the published 2027 future calendar where a valid cutoff bundle and eligible driver history exist. Actual historical tyre strategy requires recorded event laps; pre-2019 calendar rows alone cannot provide a real tyre strategy.

## Rookie and incomplete-event prediction behaviour

- A driver with personal pre-cutoff lap history is modelled from that driver's own observations.
- A confirmed season-lineup rookie with no personal F1 laps can be modelled using prior same-team/teammate lap observations. The result is explicitly labelled as a team-history proxy and receives reduced confidence; it is not presented as the rookie's own historical performance.
- If a completed current-season calendar event has no imported participant feed, the selector can use the last observed entry list from an earlier event in the same season. The UI labels these entries as not independently verified for the selected event. When actual event participant data exists, that takes precedence.
- Startup synchronization prepares cutoff-safe prediction bundles for missing-observation rounds in the current season as well as future calendar events. Historical race observations are never included from after the selected event's cutoff.
- Track maps prefer an available official Formula1.com circuit map image, then stored FastF1 GPS geometry, then a locally bundled schematic. If an official map URL is unavailable, the UI falls back rather than showing a broken image.
