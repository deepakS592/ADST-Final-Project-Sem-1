# Data providers, coverage and attribution

Provider capabilities below were checked on 12 December 2026. Provider limits and terms can change; recheck source documentation before increasing request volume or using data commercially.

| Provider | Used capability | Current limitation |
|---|---|---|
| FastF1 | Calendar/schedule, race-session timing and the existing lap import path | Detailed timing, position and telemetry are documented from 2018 onward; the live recorder saves raw data for post-session processing. [FastF1 data reference](https://github.com/theOehrly/Fast-F1/blob/main/docs/data_reference/index.rst), [live timing recorder](https://github.com/theOehrly/Fast-F1/blob/main/fastf1/livetiming/client.py) |
| Jolpica F1 | Calendar and selected lap/pit-stop data through the existing adapter | Current unauthenticated limits are documented as 4 requests/second burst and 500/hour sustained; pagination supports `limit` and `offset`, with page limit up to 100. Cache responses and do not issue one request per lap. [API schema](https://api.jolpi.ca/docs/), [rate limits](https://github.com/jolpica/jolpica-f1/blob/main/docs/rate_limits.md) |
| Open-Meteo | Forecast and gridded historical weather through `services/weather_service.py` | Forecast horizon depends on the selected API model; its public free API is for non-commercial use. Weather data requires CC BY 4.0 attribution. [Forecast docs](https://open-meteo.com/en/docs), [historical docs](https://open-meteo.com/en/docs/historical-weather-api), [terms/pricing](https://open-meteo.com/en/pricing) |
| Formula 1 / FIA | Source-linked published 2027 season roster and existing source overrides | No automatic official entry-list or tyre-nomination ingestion has been implemented in this upgrade. No unverified starting entries are fabricated. |

## Source semantics

`available` means stored observations exist. `unavailable` means the local store has no relevant records; it is not proof that a provider is down. `historical_source_not_supported` is used only when the documented source scope excludes the data type and no observations were imported. Future event cells are `not_applicable` until they occur. Provider health and retrieved time are represented by ingestion runs, not inferred from empty data cells.

The free Open-Meteo endpoint is intended for non-commercial use and the data attribution should appear where weather is presented. Confirm applicable licensing before commercial use. Jolpica's terms specify non-commercial use and CC BY-NC-SA 4.0; attribution and license obligations apply to any redistributed derived package. [Jolpica terms](https://github.com/jolpica/jolpica-f1/blob/main/TERMS.md)

## Source-linked schedule corrections and tyre nominations

- `data/processed/event_metadata_overrides.csv` stores source-linked corrections for schedule changes not reflected in the saved FastF1 ledger. The included 2026 Bahrain-in-Malaysia entry uses Formula 1's timetable for Sepang, Kuala Lumpur, the October 4 start, and the 56-lap distance: [official F1 timetable](https://www.formula1.com/en/latest/article/formula-1-gulf-air-bahrain-grand-prix-in-malaysia-2026.1IHoy7D2dfCIugb5mH78cE).
- `data/processed/event_tyre_nominations.csv` contains source-linked event nominations. Pirelli's release explicitly maps C3/C4/C5 as Hard/Medium/Soft for 2026 Baku and Singapore. For Sepang, the release names the C2–C4 range but its text does not state each role; the project records the official range while leaving its Hard/Medium/Soft mapping unavailable until the official table is verified. Event roles must not be generalized to other races.
- `data/processed/tyre_allocations.csv` is a separate register for source-backed set counts and Sprint status. It is empty until verified event counts are available. Missing set counts use the labeled model baseline, not an official claim.
- Every event nomination or allocation should include `Source`, `SourceURL`, `VerifiedAt`, and `Status`. The loader ignores unverified values for official display.

## Existing source labels

- FastF1 supplies schedule and race-session observations to the local update workflow. The dashboard's completed-event selector requires usable event data; upcoming schedule rows do not imply results or entries.
- Lap event dates are day-precision. When the schedule has a published start time, it is shown separately, but model cutoffs remain conservatively at midnight UTC for the event date.
- Historical weather is gridded reanalysis near the event location, not circuit sensor data. Forecast requests are shown only within the provider horizon. The project does not claim weather-forecast backtest accuracy from historical reanalysis.
- Lap-time estimates, compound profiles, degradation rates, pit-window support, strategy times and confidence are model estimates. Confidence is a data-support score, not probability of winning. Missing values remain unavailable or explicitly estimated.
# Historical results source

The resumable history importer uses the Jolpica F1 Ergast-compatible API for published schedules, classifications/results, qualifying, laps and pit stops. The endpoint family and `limit`/`offset` pagination are documented by Jolpica: https://github.com/jolpica/jolpica-f1/blob/main/docs/README.md. Source records are attributed to Jolpica F1 in canonical tables; unsupported or missing values remain NULL. Jolpica usage is subject to the provider's published terms and rate limits.

FastF1 continues to supply the project's post-session detailed data where available. Its current data reference states that detailed timing/session/telemetry is available from 2018 onward and that live-stream recording is for recording the stream for later processing: https://github.com/theOehrly/Fast-F1/blob/main/docs/data_reference/index.rst. This application does not claim to have an authenticated live timing adapter.
