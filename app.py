"""Flask entry point for the SQLite-backed F1 pit-stop strategy application."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import numpy as np
import pandas as pd
from flask import Flask, jsonify, render_template, request

from services.backtesting_service import backtest_event
from services.analytics.data_coverage import season_coverage
from services.data_service import app_today, circuit_analysis, classify_event_status, completed_events_for_season, driver_options_for_event, event_prediction_state, events_for_season, focus_event, import_project_data, quality_report, race_distance_context, season_catalog, selected_season_context, seasons, track_asset_for_event
from services.database import connect, get_event, initialize_schema, table_count
from services.ingestion.ledger import ingestion_history, provider_status, sync_job_history
from services.prediction_service import PredictionArtifactUnavailable, PredictionValidationError, clear_lap_cache, predict_strategy
from services.weather_service import cached_weather, historical_weather, live_weather, refresh_historical_weather, store_weather
from startup_sync import sync_status_snapshot

PROJECT_ROOT = Path(__file__).resolve().parent


def create_app(*, initialize_data: bool = True) -> Flask:
    application = Flask(__name__)
    application.config.update(JSON_SORT_KEYS=False, MAX_CONTENT_LENGTH=64 * 1024)
    initialize_schema()
    if initialize_data and table_count("laps") == 0:
        import_project_data()
    # Synchronization runs as `python -m scripts.sync_all` in a separate
    # scheduler process. Flask/Gunicorn workers must remain request-only.

    @application.get("/")
    def index():
        return render_template("index.html")

    @application.get("/api/health")
    def health():
        return jsonify({"status": "ok", "database": "SQLite", "lap_rows": table_count("laps")})

    @application.get("/api/sync-status")
    def api_sync_status():
        return jsonify(_json_safe(sync_status_snapshot()))

    def event_bundle_status(event: dict, prediction_state: dict, cutoff_date: str) -> dict:
        state = str(prediction_state.get("state", "")).upper()
        has_actual_laps = False
        with connect() as connection:
            has_actual_laps = connection.execute(
                "SELECT 1 FROM laps WHERE event_id=? LIMIT 1", (str(event["event_id"]),)
            ).fetchone() is not None
        if state == "IN_PROGRESS" or (state == "COMPLETED" and has_actual_laps):
            return {
                "status": "NOT_REQUIRED", "available": False, "event_id": str(event["event_id"]),
                "cutoff_utc": f"{cutoff_date}T00:00:00Z", "data_version": None,
                "reason": "Actual race data is available; use the recorded historical strategy." if has_actual_laps else "Pre-race prediction is locked while the race is in progress.",
                "instruction": None,
            }
        # A completed calendar event with no imported race laps can still be
        # evaluated as a strict pre-race simulation using its event/season roster.
        from pre_race_analysis import prediction_bundle_status
        return prediction_bundle_status(str(event["event_id"]), f"{cutoff_date}T00:00:00Z")

    @application.get("/api/next-event")
    @application.get("/api/focus-event")
    def api_focus_event():
        event = focus_event()
        if not event:
            return jsonify({"error": "No current or upcoming event is in the local schedule. Refresh the schedule data."}), 503
        choices = driver_options_for_event(str(event["event_id"]))
        with connect() as connection:
            row = connection.execute("SELECT value FROM app_metadata WHERE key='imported_at_utc'").fetchone()
            forecast_row = connection.execute(
                "SELECT payload_json, retrieved_at FROM weather_snapshots WHERE event_id=? AND kind='forecast'",
                (str(event["event_id"]),),
            ).fetchone()
        forecast_available = False
        forecast_updated = None
        if forecast_row:
            forecast_updated = forecast_row["retrieved_at"]
            try:
                forecast_available = bool(json.loads(forecast_row["payload_json"]).get("available"))
            except (TypeError, json.JSONDecodeError):
                pass
        return jsonify(_json_safe({
            "event": event,
            "season_context": event.get("season_context"),
            "drivers": choices["drivers"],
            "driver_selection": {"type": choices["selection_type"], "confirmed": choices["confirmed"]},
            "planning_date": event.get("planning_date"),
            "historical_data_updated_at_utc": row[0] if row else None,
            "forecast_available": forecast_available,
            "forecast_updated_at_utc": forecast_updated,
        }))

    @application.get("/api/event-context/<event_id>")
    def api_event_context(event_id: str):
        event = get_event(event_id)
        if not event:
            return jsonify({"error": "Race not found."}), 404
        event.update(race_distance_context(event))
        if event.get("race_distance") is not None:
            event["race_laps"] = event["race_distance"]
        status = classify_event_status(event, app_today())
        cutoff_date = app_today().isoformat() if status == "CURRENT" else str(event.get("event_date") or "")[:10]
        if not cutoff_date:
            cutoff_date = app_today().isoformat()
        prediction_state = event_prediction_state(event)
        event = {**event, "race_start_time_utc": prediction_state["race_start_time_utc"]}
        season_context = selected_season_context(int(event["season"]))
        choices = driver_options_for_event(event_id, include_historical_candidates=False)
        with connect() as connection:
            has_actual_lap_data = connection.execute(
                "SELECT 1 FROM laps WHERE event_id=? LIMIT 1", (str(event_id),)
            ).fetchone() is not None
        forecast = {"available": False, "retrieved_at": None, "source": None}
        with connect() as connection:
            row = connection.execute(
                "SELECT retrieved_at, source, payload_json FROM weather_snapshots "
                "WHERE event_id=? AND kind='forecast' ORDER BY retrieved_at DESC LIMIT 1",
                (str(event_id),),
            ).fetchone()
        if row:
            try:
                package = json.loads(row["payload_json"])
                forecast = {
                    "available": bool(package.get("available")),
                    "retrieved_at": row["retrieved_at"],
                    "source": row["source"],
                    "horizon_days": (package.get("forecast") or {}).get("lead_days"),
                    "dry_baseline_assumption_applied": not bool(package.get("forecast", {}).get("available")),
                }
            except (TypeError, json.JSONDecodeError):
                pass
        circuit = str(event.get("circuit") or "Unknown")
        history = circuit_analysis(circuit, before=cutoff_date, exclude_event_id=event_id)
        bundle_status = event_bundle_status(event, prediction_state, cutoff_date)
        cached = cached_weather(event_id)
        from services.circuit_intelligence import event_layout, latest_circuit_layout
        stored_layout = event_layout(event_id)
        if not stored_layout:
            stored_layout = latest_circuit_layout(circuit, str(event.get("event_date") or ""), exclude_event_id=event_id)
        layout = None
        layout_svg_url = None
        if stored_layout:
            # event_id in circuit_layouts identifies the event that supplied
            # the stored GPS data. It can differ from the target event above.
            source_event_id = str(stored_layout.get("source_event_id") or stored_layout.get("event_id") or event_id)
            layout_svg_url = f"/api/circuit-layout/{source_event_id}/svg"
            layout = {
                "status": stored_layout.get("status"), "layout_id": stored_layout.get("layout_id"),
                "layout_name": stored_layout.get("layout_name"), "geometry": stored_layout.get("geometry"),
                "source_event_id": source_event_id,
                "source_season": stored_layout.get("source_season") or stored_layout.get("season"),
                "reference_note": stored_layout.get("reference_note"),
                "source": stored_layout.get("source"), "source_url": stored_layout.get("source_url"),
                "license_note": stored_layout.get("license_note"),
                "svg_url": layout_svg_url,
            }
        stored_geometry = (stored_layout or {}).get("geometry") or {}
        track_asset = track_asset_for_event(circuit, int(event.get("season") or 0))
        track = {
            "circuit": circuit,
            "country": event.get("country"),
            "location": event.get("location"),
            "race_laps": event.get("race_distance"),
            "length_km": event.get("track_length_km") or stored_geometry.get("track_length_km"),
            "turns": event.get("turns") or stored_geometry.get("turn_count") or (len(stored_geometry.get("turns", [])) or None),
            "layout": layout,
            **track_asset,
        }
        if layout:
            # Keep `track.url` bound to the persisted GPS source event. The
            # frontend can still prioritize a verified local official image.
            track["url"] = layout_svg_url
            track["status"] = layout["status"]
            track["asset_status"] = track_asset.get("status")
            track["layout_source_event_id"] = layout["source_event_id"]
            track["layout_source_season"] = layout["source_season"]
        return jsonify(_json_safe({
            "event": {**event, "event_status": status},
            "season_context": season_context,
            "data_availability": season_context.get("data_availability", {}),
            "race_status": status,
            "prediction_state": prediction_state,
            "has_actual_lap_data": has_actual_lap_data,
            "race_distance": event.get("race_distance"),
            "race_date": event.get("event_date"),
            "forecast": forecast,
            "weather_context": {
                "source": forecast.get("source") or cached.get("source") or "unknown",
                "forecast_available": bool(forecast.get("available")),
                "forecast_horizon_days": forecast.get("horizon_days"),
                "dry_baseline_assumption_applied": not bool(forecast.get("available")),
            },
            "cutoff_date": cutoff_date,
            "track": track,
            "circuit_analysis": history,
            "cached_weather": cached,
            "model_bundle": bundle_status,
            "analysis_availability": {
                "track_history": int(history.get("coverage", {}).get("race_count", 0)) > 0,
                "driver_prediction": bool(bundle_status.get("available")),
                "driver_entries_confirmed": bool(choices["confirmed"]),
            },
            "driver_selection": {
                "type": choices["selection_type"],
                "confirmed": choices["confirmed"],
                "entries_available": choices.get("entries_available", bool(choices["drivers"])),
                "season_lineup_available": choices.get("season_lineup_available", False),
                "season_lineup_confirmed": choices.get("season_lineup_confirmed", False),
                "season_lineup_source": choices.get("season_lineup_source"),
                "message": choices.get("message"),
            },
            "drivers": choices["drivers"],
            "historical_candidates": choices.get("candidates", []),
        }))

    @application.get("/api/circuit-layout/<event_id>")
    def api_circuit_layout(event_id: str):
        from services.circuit_intelligence import event_layout
        layout = event_layout(event_id)
        if not layout:
            return jsonify({"status": "UNAVAILABLE", "event_id": event_id,
                            "reason": "No event-specific TIF1 GPS track trace has been imported. Static circuit references are not verified historical layouts."}), 404
        return jsonify(_json_safe({key: layout.get(key) for key in (
            "event_id", "layout_id", "layout_name", "geometry", "turns", "source", "source_url", "license_note", "status"
        )}))

    @application.get("/api/circuit-layout/<event_id>/svg")
    def api_circuit_layout_svg(event_id: str):
        from flask import Response
        from services.circuit_intelligence import event_layout
        layout = event_layout(event_id)
        if not layout:
            return jsonify({"error": "No event-specific circuit geometry is available."}), 404
        raw = layout.get("svg_content")
        if not raw or "<svg" not in raw[:200]:
            return jsonify({"error": "The stored circuit SVG is invalid."}), 500
        return Response(raw, mimetype="image/svg+xml", headers={"X-Content-Type-Options": "nosniff"})

    @application.get("/api/bundle-status/<event_id>")
    def api_bundle_status(event_id: str):
        event = get_event(event_id)
        if not event:
            return jsonify({"error": "Race not found."}), 404
        status = classify_event_status(event, app_today())
        cutoff_date = app_today().isoformat() if status == "CURRENT" else str(event.get("event_date") or "")[:10]
        if not cutoff_date:
            cutoff_date = app_today().isoformat()
        prediction_state = event_prediction_state(event)
        return jsonify(_json_safe(event_bundle_status(event, prediction_state, cutoff_date)))

    @application.get("/api/seasons")
    def api_seasons():
        catalog = season_catalog()
        # Keep the selector deliberately small: the active season plus its six
        # predecessors (e.g. 2021–2027, then 2022–2028 next year). Older rows
        # remain in SQLite and continue to contribute to historical features.
        active = int(catalog.get("active_season") or app_today().year)
        minimum = max(1950, active - 6)
        visible = list(range(minimum, active + 1))
        states_by_year = {int(row["season"]): row for row in catalog.get("season_states", [])
                          if minimum <= int(row["season"]) <= active}
        states = [states_by_year.get(year, {"season": year, "state": "UNAVAILABLE",
                   "label": "CALENDAR UNAVAILABLE", "calendar_status": "UNAVAILABLE",
                   "calendar_events": 0, "scheduled_races": 0, "historical_races": 0,
                   "data_availability": {"calendar_data": False, "historical_data": False,
                                         "current_season_observations": 0,
                                         "future_season_pre_race_context": False}})
                  for year in visible]
        return jsonify({**catalog, "seasons": visible, "season_states": states,
                        "selection_window": {"first_season": minimum, "last_season": active}})

    @application.get("/api/event-state/<event_id>")
    def api_event_state(event_id: str):
        event = get_event(event_id)
        if not event:
            return jsonify({"error": "Race not found."}), 404
        return jsonify(event_prediction_state(event))

    @application.get("/api/events")
    def api_events():
        season_value = request.args.get("season", "")
        if not season_value.isdigit():
            return jsonify({"error": "Choose a valid season."}), 400
        events = events_for_season(int(season_value))
        status_filter = request.args.get("status", "").strip().upper()
        if status_filter in {"UPCOMING", "FUTURE"}:
            events = [event for event in events if event["event_status"] == "UPCOMING"]
        elif status_filter in {"AVAILABLE", "CURRENT_UPCOMING"}:
            events = [event for event in events if event["event_status"] in {"CURRENT", "UPCOMING"}]
        elif status_filter and status_filter not in {"ALL", "ANY"}:
            return jsonify({"error": "Status must be upcoming, available, or all."}), 400
        return jsonify({"season": int(season_value), "season_context": selected_season_context(int(season_value)), "events": events})

    @application.get("/api/historical-events")
    def api_historical_events():
        season_value = request.args.get("season", "")
        if not season_value.isdigit():
            return jsonify({"error": "Choose a valid season."}), 400
        return jsonify({"events": completed_events_for_season(int(season_value))})

    @application.get("/api/drivers")
    def api_drivers():
        event_id = request.args.get("event_id", "").strip()
        if not event_id:
            return jsonify({"error": "Choose a race before selecting a driver."}), 400
        return jsonify(_json_safe(driver_options_for_event(event_id, include_historical_candidates=False)))

    @application.post("/api/predict")
    def api_predict():
        body = request.get_json(silent=True) or {}
        event_id, driver = str(body.get("event_id", "")).strip(), str(body.get("driver", "")).strip()
        if not event_id or not driver:
            return jsonify({"error": "Select a race and a participating driver."}), 400
        event = get_event(event_id)
        if event:
            state = str(event_prediction_state(event).get("state") or "UNKNOWN").strip().upper().replace(" ", "_")
            if state == "IN_PROGRESS":
                return jsonify({"error": "RACE IN PROGRESS — PRE-RACE PREDICTION LOCKED", "prediction_state": state}), 409
            if state == "COMPLETED":
                with connect() as connection:
                    has_actual_laps = connection.execute(
                        "SELECT 1 FROM laps WHERE event_id=? LIMIT 1", (str(event_id),)
                    ).fetchone() is not None
                if has_actual_laps:
                    return jsonify({"error": "ACTUAL RACE DATA EXISTS — USE HISTORICAL STRATEGY VIEW", "prediction_state": state}), 409
        try:
            prediction = predict_strategy(
                event_id,
                driver,
                fetch_weather=body.get("fetch_weather", True),
                refresh_weather=bool(body.get("refresh_weather", False)),
                driver_selection=str(body.get("driver_selection") or "confirmed"),
            )
        except PredictionValidationError as error:
            return jsonify({"error": str(error), "code": error.code, "details": _json_safe(error.details)}), 400
        except ValueError as error:
            return jsonify({"error": str(error), "code": "INVALID_PREDICTION_INPUT", "details": {}}), 400
        except PredictionArtifactUnavailable as error:
            return jsonify({"error": str(error), "artifact_ready": False}), 503
        except Exception as error:
            request_id = uuid.uuid4().hex[:10]
            application.logger.exception("Pit-stop prediction failed")
            return jsonify({
                "error": "The analysis stopped before returning a strategy. Retry once; if it continues, refresh the included data.",
                "request_id": request_id,
                "detail": str(error)[:240],
            }), 500
        try:
            from services.analytics.prediction_accuracy import store_prediction
            prediction["prediction_history_id"] = store_prediction(prediction)
        except Exception:
            # Prediction logging is additive and must not break strategy delivery.
            application.logger.exception("Could not persist prediction history")
        return jsonify(_json_safe(prediction))

    @application.post("/api/historical-strategy")
    def api_historical_strategy():
        """Return the actual tyre strategy observed in a completed event."""
        body = request.get_json(silent=True) or {}
        event_id = str(body.get("event_id", "")).strip()
        driver = str(body.get("driver", "")).strip()
        if not event_id or not driver:
            return jsonify({"error": "Select a completed race and one of its participating drivers."}), 400
        try:
            from services.backtesting_service import historical_strategy_for_driver
            return jsonify(_json_safe(historical_strategy_for_driver(event_id, driver)))
        except ValueError as error:
            return jsonify({"error": str(error)}), 400
        except Exception:
            application.logger.exception("Historical strategy reconstruction failed")
            return jsonify({"error": "The recorded strategy could not be reconstructed for this driver and race."}), 500

    @application.post("/api/backtest")
    def api_backtest():
        body = request.get_json(silent=True) or {}
        event_id, driver = str(body.get("event_id", "")).strip(), str(body.get("driver", "")).strip()
        if not event_id or not driver:
            return jsonify({"error": "Select a completed race and a participating driver."}), 400
        try:
            return jsonify(_json_safe(backtest_event(event_id, driver)))
        except ValueError as error:
            return jsonify({"error": str(error)}), 400
        except PredictionArtifactUnavailable as error:
            return jsonify({"error": str(error)}), 503
        except Exception:
            application.logger.exception("Backtest failed")
            return jsonify({"error": "The backtest could not be completed for this race and driver."}), 500

    @application.post("/api/backtest/field")
    def api_backtest_field():
        body = request.get_json(silent=True) or {}
        event_id = str(body.get("event_id", "")).strip()
        if not event_id:
            return jsonify({"error": "Select a completed race for full-field backtesting."}), 400
        try:
            from services.backtesting_service import backtest_event_field
            return jsonify(_json_safe(backtest_event_field(event_id)))
        except ValueError as error:
            return jsonify({"error": str(error)}), 400
        except Exception:
            application.logger.exception("Full-field backtest failed")
            return jsonify({"error": "Full-field backtesting could not be completed for this race."}), 500

    @application.post("/api/backtest/season")
    def api_backtest_season():
        body = request.get_json(silent=True) or {}
        season = body.get("season")
        if not isinstance(season, int) or season < 1950 or season > 2200:
            return jsonify({"error": "Select a valid season for season backtesting."}), 400
        try:
            from services.backtesting_service import backtest_season
            return jsonify(_json_safe(backtest_season(season)))
        except Exception:
            application.logger.exception("Season backtest failed")
            return jsonify({"error": "Season backtesting could not be completed."}), 500

    @application.get("/api/weather/<event_id>")
    def api_weather(event_id: str):
        from services.database import get_event
        event = get_event(event_id)
        if not event:
            return jsonify({"error": "Race not found."}), 404
        force_refresh = request.args.get("refresh", "0").casefold() in {"1", "true", "yes"}
        package = live_weather(event, force_refresh=force_refresh)
        store_weather(event_id, package)
        event_history = historical_weather(event_id)
        include_historical = request.args.get("history", "0").casefold() in {"1", "true", "yes"}
        if classify_event_status(event, app_today()) == "COMPLETED":
            include_historical = True
        if include_historical and not event_history.get("available"):
            try:
                refresh_historical_weather(event)
                event_history = historical_weather(event_id)
            except Exception:
                pass
        if event_history.get("available"):
            stored_history = {**event_history, "scope": "event"}
        else:
            from services.weather_service import historical_weather_for_circuit
            stored_history = historical_weather_for_circuit(
                str(event.get("circuit") or "Unknown"), before=str(event.get("event_date") or "")[:10]
            )
            stored_history["scope"] = "circuit"
        # When the event date is outside the live forecast horizon, expose a
        # clearly labeled circuit-climate prior. It is not presented as a forecast.
        forecast = package.get("forecast") or {}
        if not forecast.get("available") and stored_history.get("available"):
            observations = max(1, int(stored_history.get("observations", stored_history.get("observation_count", 0)) or 0))
            wet_hours = max(0, int(stored_history.get("wet_hours") or 0))
            forecast.update({
                "historical_fallback_available": True,
                "historical_wet_fraction": min(1.0, wet_hours / observations),
                "source": "historical circuit weather prior; not an event-date forecast",
            })
            package["forecast"] = forecast
        return jsonify(_json_safe({"live": package, "historical": stored_history, "retrieved_at_utc": package.get("retrieved_at_utc"), "cache_status": package.get("cache_status")}))

    @application.get("/api/quality")
    def api_quality():
        return jsonify(_json_safe(quality_report()))

    @application.get("/api/data-coverage")
    def api_data_coverage():
        season_value = request.args.get("season", "").strip()
        if not season_value.isdigit() or not 1950 <= int(season_value) <= 2200:
            return jsonify({"error": "Choose a valid season between 1950 and 2200."}), 400
        return jsonify(_json_safe(season_coverage(int(season_value))))

    @application.get("/api/ingestion/status")
    def api_ingestion_status():
        try:
            run_limit = int(request.args.get("limit", 50))
        except (TypeError, ValueError):
            return jsonify({"error": "Limit must be a positive integer."}), 400
        if run_limit < 1 or run_limit > 250:
            return jsonify({"error": "Limit must be between 1 and 250."}), 400
        return jsonify(_json_safe({
            "runs": ingestion_history(limit=run_limit),
            "jobs": sync_job_history(limit=min(run_limit, 100)),
        }))

    @application.get("/api/providers/status")
    def api_provider_status():
        return jsonify(_json_safe({
            "providers": provider_status(),
            "basis": "last recorded ingestion outcome; this endpoint does not perform a network health probe",
        }))

    @application.get("/api/prediction-accuracy")
    def api_prediction_accuracy():
        from services.analytics.prediction_accuracy import prediction_accuracy_summary
        return jsonify(_json_safe(prediction_accuracy_summary()))

    @application.get("/api/models/registry")
    def api_model_registry():
        from services.model_registry import model_history
        return jsonify(_json_safe({"models": model_history()}))

    @application.get("/api/live/status")
    def api_live_status():
        from services.live_monitor import live_status
        return jsonify(_json_safe(live_status()))

    @application.get("/api/data-center")
    def api_data_center():
        from services.analytics.data_coverage import season_coverage
        from services.database import connect, is_postgres
        from services.ingestion.ledger import provider_status
        with connect() as connection:
            sync = connection.execute("SELECT finished_at_utc,status FROM sync_jobs WHERE status='SUCCEEDED' ORDER BY finished_at_utc DESC LIMIT 1").fetchone()
            failures = int(connection.execute("SELECT COUNT(*) FROM ingestion_runs WHERE status IN ('FAILED','PARTIAL')").fetchone()[0])
            evaluated = connection.execute("SELECT MAX(compared_at_utc) FROM prediction_comparisons").fetchone()
            model = connection.execute("SELECT version,model_name,approval_status,created_at_utc FROM model_registry ORDER BY created_at_utc DESC LIMIT 1").fetchone()
        season_value = request.args.get("season", "").strip()
        coverage = season_coverage(int(season_value)) if season_value.isdigit() and 1950 <= int(season_value) <= 2200 else None
        return jsonify(_json_safe({"database": "PostgreSQL" if is_postgres() else "SQLite",
            "last_successful_sync": sync[0] if sync else None, "provider_health": provider_status(),
            "season_coverage": coverage, "ingestion_failures_or_partials": failures,
            "model": dict(model) if model else None, "last_prediction_evaluation": evaluated[0] if evaluated else None,
            "live_data": __import__("services.live_monitor", fromlist=["live_status"]).live_status()}))

    @application.post("/api/update")
    def api_update():
        body = request.get_json(silent=True) or {}
        try:
            result = import_project_data(force=bool(body.get("force", True)))
            clear_lap_cache()
            return jsonify(_json_safe(result))
        except Exception:
            application.logger.exception("Local data refresh failed")
            return jsonify({"error": "SQLite could not be refreshed from the included local datasets."}), 500

    @application.get("/api/model-metrics")
    def api_model_metrics():
        metrics_path = PROJECT_ROOT / "data" / "processed" / "model_metrics.json"
        if not metrics_path.exists():
            return jsonify({"metrics": {}, "reason": "No saved model metrics are available."})
        try:
            return jsonify(json.loads(metrics_path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            return jsonify({"metrics": {}, "reason": "Saved model metrics could not be read."})

    return application


def _json_safe(value):
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if value is None or value is pd.NA:
        return None
    if isinstance(value, (np.integer, np.floating, np.bool_)):
        return value.item()
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if isinstance(value, float) and not np.isfinite(value):
        return None
    return value


app = create_app()

# Keep calendars and newly completed race data fresh without requiring the user
# to run a manual command. A SQLite job lease prevents duplicate syncs when
# multiple WSGI workers start on the same host.
try:
    from startup_sync import schedule_startup_sync
    schedule_startup_sync()
except Exception:
    app.logger.exception("Automatic F1 data synchronization could not be scheduled")

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
