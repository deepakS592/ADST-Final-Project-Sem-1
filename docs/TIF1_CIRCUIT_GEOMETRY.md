# TIF1 public circuit GPS geometry

The circuit geometry updater uses TIF1 (`tif1>=0.11.3,<0.12`) as its default telemetry source. TIF1's public event/session API supplies a session by the event's season and Grand Prix name; when that lookup fails, the updater retries using the database round number. It retrieves the fastest lap's telemetry and optional corner positions. The map updater does not import FastF1, use F1 credentials, or invoke the FastF1 authenticated telemetry endpoint.

Install the project dependencies in the project's Python environment:

```powershell
python -m pip install -r requirements.txt
```

Run one event, one season, or all completed events from 2018 onward:

```powershell
python -m scripts.update_circuit_geometry 2024-08-d8c31f8b60
python -m scripts.update_circuit_geometry --season 2024
python -m scripts.update_circuit_geometry --all-completed
```

TIF1's cache is kept under the project's ignored `cache/tif1/` folder. The updater records the provider, event, season, circuit, valid GPS sample count, corners, and retrieval timestamp in the existing `circuit_layouts` record. A trace must contain at least 30 distinct valid X/Y samples. Missing corners are allowed. A smaller incoming trace does not replace an existing valid layout. Each event failure is reported while the bulk run continues.

Stored geometry is derived from TIF1 / TracingInsights public telemetry and uses FastF1-derived data. The TIF1 software license does not itself grant redistribution rights to upstream telemetry; the row's `license_note` retains this distinction.
