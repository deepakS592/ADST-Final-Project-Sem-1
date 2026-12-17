# Machine-learning pipeline

## Current behavior

The existing Random Forest lap-time regressor and next-tyre classifier remain the champion artifacts. Pre-race predictions load a cutoff-safe event bundle and do not train models inside a request. The selected event and data at/after the event cutoff are excluded as described in the README's ML method section. The strategy simulator continues to evaluate physically feasible plans and reports data support rather than win probability.

## Registry and controlled promotion

`services/model_registry.py` records artifact checksums, versions, feature schema, data fingerprint, runtime versions, training window, metrics, approval status and rollback pointer. The offline event-bundle builder registers each cutoff artifact after atomic write. Prediction checks its checksum, current feature schema and training-data fingerprint when a registry record exists; unregistered legacy bundles remain compatible. The selected `model_id` and version are returned and stored with prediction history. `python -m scripts.evaluate_models --register --name <name> --version <version> --artifact <path> --metrics-json <metrics.json>` registers an already trained and evaluated artifact. Promotion is explicit and requires a numeric metric plus `evaluation_status: TEMPORAL_VALIDATED` and positive `evaluation_samples`:

```powershell
python -m scripts.evaluate_models --promote <model-id> --metric mae --direction lower --minimum-improvement 0.0
```

The registry refuses missing/untested metrics, checksum changes, candidates with a different champion feature schema, or candidates worse than the champion; `rollback_model` restores the previous registered champion. The external worker can build missing upcoming cutoff bundles outside Flask, but does not promote a champion. Existing RF pickles remain untouched.

The registry does not select an arbitrary champion to override event-specific cutoff bundles. Automatic challenger evaluation and champion promotion are intentionally absent. Model files must be shared durably between Render web/Cron services before hosted artifact persistence can be guaranteed.

## Verification before future promotion work

Training must continue to run in the existing offline scripts, outside web requests. Promotion remains a deliberate operator action after checking temporal cutoff validation, input schema compatibility, per-season/circuit error, support size and the saved checksum.
