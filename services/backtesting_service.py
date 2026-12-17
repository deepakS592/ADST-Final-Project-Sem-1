"""One-event, strict pre-race backtesting from data held in SQLite."""

from __future__ import annotations

import pandas as pd

from services.data_service import classify_event_status, drivers_for_event, events_for_season
from services.database import event_laps, get_event
from services.prediction_service import predict_strategy


def historical_strategy_for_driver(event_id: str, driver: str) -> dict:
    """Reconstruct the actual tyre stints and pit laps recorded for a completed race.

    This view uses observations from the selected event itself. It does not run a
    prediction model, fit a model, or describe simulated data as an actual result.
    """
    event = get_event(str(event_id))
    if not event:
        raise ValueError("The selected race is not available in the local database.")
    if classify_event_status(event) != "COMPLETED":
        raise ValueError("Actual historical strategy is available only for completed races.")

    driver_code = str(driver or "").strip().upper()
    if not driver_code:
        raise ValueError("Choose a driver from the selected race.")
    participants = drivers_for_event(str(event_id))
    participant = next((row for row in participants
                        if str(row.get("driver_code") or "").strip().upper() == driver_code), None)
    if participant is None:
        raise ValueError("Choose a driver who actually participated in this race.")

    laps = event_laps(str(event_id))
    if laps.empty or "Driver" not in laps.columns:
        raise ValueError("No recorded lap observations are available for this race.")
    rows = laps[laps["Driver"].astype(str).str.strip().str.upper() == driver_code].copy()
    if rows.empty or "LapNumber" not in rows.columns:
        raise ValueError(f"No recorded race laps are available for {driver_code} in this event.")
    rows["LapNumber"] = pd.to_numeric(rows["LapNumber"], errors="coerce")
    rows = rows.dropna(subset=["LapNumber"]).sort_values("LapNumber")
    if rows.empty:
        raise ValueError(f"No usable lap numbers are available for {driver_code} in this event.")

    # Prefer the source stint identifier. If it is absent, infer consecutive
    # observed stints only from actual compound transitions.
    if "Stint" in rows.columns and rows["Stint"].notna().any():
        rows["_stint_key"] = rows["Stint"].ffill()
    elif "Compound" in rows.columns:
        compounds_for_split = rows["Compound"].fillna("UNKNOWN").astype(str).str.upper()
        rows["_stint_key"] = compounds_for_split.ne(compounds_for_split.shift()).cumsum()
    else:
        rows["_stint_key"] = 1

    stints = []
    for stint_number, group in rows.groupby("_stint_key", sort=True, dropna=True):
        lap_numbers = pd.to_numeric(group["LapNumber"], errors="coerce").dropna()
        if lap_numbers.empty:
            continue
        compound = "UNKNOWN"
        if "Compound" in group.columns:
            compounds = group["Compound"].dropna().astype(str).str.strip().str.upper()
            compounds = compounds[~compounds.isin({"", "NAN", "NONE", "UNKNOWN"})]
            if not compounds.empty:
                compound = str(compounds.mode().iloc[0])
        tyre_age = None
        if "TyreLife" in group.columns:
            ages = pd.to_numeric(group["TyreLife"], errors="coerce").dropna()
            if not ages.empty:
                tyre_age = round(float(ages.mean()), 1)
        start_lap, end_lap = int(lap_numbers.min()), int(lap_numbers.max())
        stints.append({
            "stint": len(stints) + 1,
            "compound": compound,
            "start_lap": start_lap,
            "end_lap": end_lap,
            "laps": int(lap_numbers.nunique()),
            "mean_tyre_age": tyre_age,
        })

    if not stints:
        raise ValueError(f"No usable tyre-stint observations are available for {driver_code}.")

    pit_laps = []
    for index, stint in enumerate(stints[:-1]):
        next_start = int(stints[index + 1]["start_lap"])
        pit_lap = max(0, next_start - 1)
        stint["pit_after_lap"] = pit_lap
        pit_laps.append(pit_lap)
    if stints:
        stints[-1]["pit_after_lap"] = None

    known_compounds = [row["compound"] for row in stints if row["compound"] != "UNKNOWN"]
    strategy = " → ".join(known_compounds) if known_compounds else "Tyre compounds unavailable"
    observed_laps = int(rows["LapNumber"].nunique())
    try:
        from services.data_service import race_distance_context
        distance_context = race_distance_context(event)
        race_distance = distance_context.get("race_distance")
    except Exception:
        race_distance = event.get("race_laps") or event.get("RaceLaps")
    try:
        expected_laps = int(race_distance) if race_distance is not None else None
    except (TypeError, ValueError):
        expected_laps = None
    coverage = (min(100.0, observed_laps / expected_laps * 100.0)
                if expected_laps and expected_laps > 0 else None)

    return {
        "event": event,
        "driver": driver_code,
        "team": participant.get("team"),
        "strategy": strategy,
        "stints": stints,
        "pit_laps": pit_laps,
        "stop_count": len(pit_laps),
        "stint_count": len(stints),
        "observed_laps": observed_laps,
        "race_distance": expected_laps,
        "lap_coverage_percent": round(coverage, 1) if coverage is not None else None,
        "source": "Stored event lap and tyre-stint observations",
        "analysis_type": "ACTUAL_HISTORICAL_STRATEGY",
        "note": "This is the tyre strategy recorded during the selected completed race. Stint compounds and pit laps are reconstructed from stored lap observations; no future data or model simulation is used.",
    }


def backtest_event(event_id: str, driver: str) -> dict:
    event = get_event(event_id)
    if not event:
        raise ValueError("The selected race is not available for backtesting.")
    if classify_event_status(event) != "COMPLETED":
        raise ValueError("Backtesting is available only for completed races with observed laps.")
    if str(driver).upper() not in {row["driver_code"] for row in drivers_for_event(event_id)}:
        raise ValueError("Choose a driver who participated in this race.")
    # Backtesting uses the same strict-cutoff model bundle as pre-race
    # predictions. Missing bundles are reported with the exact offline build
    # command; model fitting is deliberately not run inside an HTTP request.
    prediction = predict_strategy(event_id, driver, fetch_weather=False)
    actual = event_laps(event_id)
    actual = actual[actual["Driver"].astype(str).str.upper().eq(str(driver).upper())].sort_values("LapNumber")
    grouped = actual.dropna(subset=["Stint"]).groupby("Stint", sort=True)
    sequence = []
    pit_laps = []
    for _, rows in grouped:
        compounds = rows["Compound"].dropna().astype(str)
        if not compounds.empty:
            sequence.append(compounds.mode().iloc[0])
            pit_laps.append(int(rows["LapNumber"].min()) - 1)
    if pit_laps:
        pit_laps = pit_laps[1:]
    chosen = prediction["result"].get("expected_strategy", {})
    predicted_sequence = str(chosen.get("strategy", "")).split(" → ")
    compare_length = max(len(sequence), len(predicted_sequence), 1)
    return {
        "event": event,
        "driver": str(driver).upper(),
        "predicted_strategy": chosen.get("strategy"),
        "strategy": chosen.get("strategy"),
        "team": chosen.get("team"),
        "actual_strategy": " → ".join(sequence) if sequence else "Unavailable",
        "predicted_pit_laps": chosen.get("pit_laps", []),
        "actual_pit_laps": pit_laps,
        "predicted_stop_count": len(chosen.get("pit_laps", [])),
        "actual_stop_count": len(pit_laps),
        "absolute_stop_count_error": abs(len(chosen.get("pit_laps", [])) - len(pit_laps)),
        "strategy_sequence_similarity": sum(a == b for a, b in zip(predicted_sequence, sequence)) / compare_length,
        "selected_event_laps_used_for_training": prediction["result"].get("selected_event_laps_used_for_training", True),
        "training_cutoff_time_utc": prediction["result"].get("training_cutoff_time_utc"),
        "note": "Historical strategy comparison uses observed stint compounds. Evaluation-event lap data is read only after the prediction is completed.",
    }


def backtest_event_field(event_id: str) -> dict:
    """Run the existing strict-cutoff per-driver backtest for every observed entry."""
    event = get_event(event_id)
    if not event or classify_event_status(event) != "COMPLETED":
        raise ValueError("Full-field backtesting is available only for completed events.")
    participants = drivers_for_event(event_id)
    if not participants:
        raise ValueError("No source-backed event participants are available for this race.")
    reports = []
    for participant in participants:
        driver = str(participant.get("driver_code") or "").upper()
        if not driver:
            continue
        try:
            report = backtest_event(event_id, driver)
            report["status"] = "COMPLETE"
            reports.append(report)
        except Exception as error:
            reports.append({"event_id": event_id, "driver": driver, "status": "UNAVAILABLE",
                            "reason": str(error)[:300]})
    complete = [row for row in reports if row.get("status") == "COMPLETE"]
    stop_errors = [float(row["absolute_stop_count_error"]) for row in complete if row.get("absolute_stop_count_error") is not None]
    sequence = [float(row["strategy_sequence_similarity"]) for row in complete if row.get("strategy_sequence_similarity") is not None]
    pit_deviation = [abs(int(actual) - int(predicted)) for row in complete
                     for predicted, actual in zip(row.get("predicted_pit_laps", []), row.get("actual_pit_laps", []))]
    return {
        "event": event, "participants_expected": len(participants), "participants_evaluated": len(complete),
        "participants_unavailable": len(reports) - len(complete), "sample_size": len(complete),
        "mean_absolute_stop_count_error": sum(stop_errors) / len(stop_errors) if stop_errors else None,
        "mean_strategy_sequence_similarity": sum(sequence) / len(sequence) if sequence else None,
        "mean_pit_window_deviation_laps": sum(pit_deviation) / len(pit_deviation) if pit_deviation else None,
        "drivers": reports,
        "note": "Every prediction uses the existing event-specific cutoff-safe bundle; incomplete driver/event observations are reported separately.",
    }


def backtest_season(season: int) -> dict:
    """Evaluate each completed event independently; never substitutes official race times."""
    events = events_for_season(int(season))
    completed = [event for event in events if classify_event_status(event) == "COMPLETED"]
    results = []
    for event in completed:
        try:
            results.append(backtest_event_field(str(event["event_id"])))
        except Exception as error:
            results.append({"event": event, "status": "UNAVAILABLE", "reason": str(error)[:300], "sample_size": 0})
    usable = [row for row in results if row.get("status") != "UNAVAILABLE"]
    drivers: dict[str, list[dict]] = {}
    teams: dict[str, list[dict]] = {}
    circuits: dict[str, list[dict]] = {}
    strategies: dict[str, list[dict]] = {}
    all_driver_reports = []
    for event_report in usable:
        circuit = str((event_report.get("event") or {}).get("circuit") or "Unknown")
        circuits.setdefault(circuit, []).append(event_report)
        for report in event_report.get("drivers", []):
            if report.get("status") != "COMPLETE":
                continue
            all_driver_reports.append(report)
            strategies.setdefault(str(report.get("strategy") or "Unavailable"), []).append(report)
            drivers.setdefault(str(report.get("driver", "Unknown")), []).append(report)
            if report.get("team"):
                teams.setdefault(str(report["team"]), []).append(report)
    def aggregate(groups):
        output = []
        for name, reports in sorted(groups.items()):
            errors = [row["absolute_stop_count_error"] for row in reports if row.get("absolute_stop_count_error") is not None]
            output.append({"name": name, "sample_size": len(reports),
                           "mean_absolute_stop_count_error": sum(errors) / len(errors) if errors else None})
        return output
    return {"season": int(season), "calendar_events": len(events), "completed_events": len(completed),
            "events_evaluated": len(usable), "events_unavailable": len(results) - len(usable),
            "sample_size": sum(int(row.get("sample_size", 0)) for row in usable), "events": results,
            "mean_absolute_stop_count_error": (sum(float(row["absolute_stop_count_error"]) for row in all_driver_reports if row.get("absolute_stop_count_error") is not None) / len([row for row in all_driver_reports if row.get("absolute_stop_count_error") is not None])) if any(row.get("absolute_stop_count_error") is not None for row in all_driver_reports) else None,
            "mean_strategy_sequence_similarity": (sum(float(row["strategy_sequence_similarity"]) for row in all_driver_reports if row.get("strategy_sequence_similarity") is not None) / len([row for row in all_driver_reports if row.get("strategy_sequence_similarity") is not None])) if any(row.get("strategy_sequence_similarity") is not None for row in all_driver_reports) else None,
            "by_driver": aggregate(drivers), "by_team": aggregate(teams), "by_circuit": aggregate(circuits),
            "by_strategy": aggregate(strategies),
            "note": "Each event uses its own strict pre-race cutoff. Simulated race time is not compared with official elapsed time."}
