from __future__ import annotations

import math

import app as app_module
from services.circuit_intelligence import event_layout, latest_circuit_layout
from services.database import connect


def _verify_context_layout(client, target_event_id: str, expected_source_id: str | None = None):
    response = client.get(f"/api/event-context/{target_event_id}")
    assert response.status_code == 200
    payload = response.get_json()
    track = payload["track"]
    layout = track["layout"]
    assert layout
    source_id = layout["source_event_id"]
    assert source_id == expected_source_id if expected_source_id else source_id
    assert layout["layout_id"].startswith(source_id + ":")
    assert layout["source_season"]
    assert track["layout_source_event_id"] == source_id
    assert track["layout_source_season"] == layout["source_season"]
    assert layout["svg_url"] == f"/api/circuit-layout/{source_id}/svg"
    assert track["url"] == layout["svg_url"] or track.get("official_local_url")
    assert layout["geometry"]["telemetry_samples"] >= 30
    points = layout["geometry"]["points"]
    assert len(points) >= 30
    assert all(len(point) == 2 and all(math.isfinite(float(value)) for value in point) for point in points)
    svg = client.get(layout["svg_url"])
    assert svg.status_code == 200
    assert svg.mimetype == "image/svg+xml"
    assert b"<svg" in svg.data[:200]
    return payload


def test_every_event_with_a_stored_or_historical_gps_layout_uses_a_valid_source_svg():
    client = app_module.app.test_client()
    with connect() as connection:
        events = [dict(row) for row in connection.execute(
            "SELECT event_id,season,round,circuit,event_date FROM events "
            "WHERE season>=2018 ORDER BY season,round"
        )]
        layout_count = connection.execute("SELECT COUNT(*) FROM circuit_layouts").fetchone()[0]
    assert layout_count >= 174, "The release database should include its 174 imported TIF1 layouts."
    verified_source_ids = set()
    for event in events:
        stored = event_layout(event["event_id"])
        if stored:
            expected_source_id = event["event_id"]
            expected_layout_id = stored["layout_id"]
        else:
            historical = latest_circuit_layout(event["circuit"], event["event_date"],
                                               exclude_event_id=event["event_id"])
            if not historical:
                continue
            expected_source_id = historical["source_event_id"]
            expected_layout_id = historical["layout_id"]
        payload = _verify_context_layout(client, event["event_id"], expected_source_id)
        layout = payload["track"]["layout"]
        assert layout["layout_id"] == expected_layout_id
        if expected_source_id == event["event_id"]:
            assert layout["source_season"] == event["season"]
        else:
            assert layout["status"] == "HISTORICAL_REFERENCE"
            assert layout["source_season"] < event["season"]
        verified_source_ids.add(expected_source_id)
    assert len(verified_source_ids) >= 174


def test_future_singapore_suzuka_and_bahrain_use_the_historical_source_event_svg():
    client = app_module.app.test_client()
    targets = {
        "2027-18-f9b7e27377": "2026-17-d72842ae7c",
        "2027-04-2d72d8eaca": "2026-03-ab53550ba7",
        "2027-01-47e52b0e0d": "2025-04-9dfedebb77",
    }
    for target_id, source_id in targets.items():
        _verify_context_layout(client, target_id, source_id)
        context = client.get(f"/api/event-context/{target_id}").get_json()
        assert context["track"]["layout"]["status"] == "HISTORICAL_REFERENCE"
        assert context["track"]["layout"]["source_season"] < context["event"]["season"]
        assert "not event-specific" in context["track"]["layout"]["reference_note"]


def test_event_with_official_local_webp_does_not_require_a_historical_svg():
    client = app_module.app.test_client()
    with connect() as connection:
        event = connection.execute(
            "SELECT event_id FROM events WHERE season=2025 AND circuit='Monaco' LIMIT 1"
        ).fetchone()
    assert event
    context = client.get(f"/api/event-context/{event['event_id']}").get_json()
    assert context["track"].get("official_local_url", "").endswith("/monaco.webp")


def test_event_without_any_stored_or_historical_gps_layout_reports_no_layout():
    client = app_module.app.test_client()
    with connect() as connection:
        events = [dict(row) for row in connection.execute(
            "SELECT event_id,circuit,event_date FROM events ORDER BY season,round"
        )]
    candidate = next((event for event in events
                      if not event_layout(event["event_id"])
                      and not latest_circuit_layout(event["circuit"], event["event_date"],
                                                    exclude_event_id=event["event_id"])), None)
    assert candidate, "The release database should include events with no available GPS layout."
    response = client.get(f"/api/event-context/{candidate['event_id']}")
    assert response.status_code == 200
    assert response.get_json()["track"]["layout"] is None

