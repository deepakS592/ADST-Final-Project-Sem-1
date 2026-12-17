"""Offline circuit map coverage report. External image availability is not inferred from a URL."""
from __future__ import annotations

import argparse
from io import BytesIO
import json
from pathlib import Path

from PIL import Image

from services.data_service import PROJECT_ROOT, circuit_identity_key, track_asset_for_event
from services.database import connect


def build_report() -> dict:
    with connect() as conn:
        circuits = conn.execute(
            "SELECT circuit,season,event_id,event_date FROM (SELECT e.circuit,e.season,e.event_id,e.event_date,"
            "ROW_NUMBER() OVER(PARTITION BY LOWER(TRIM(e.circuit)) ORDER BY e.event_date DESC,e.season DESC,e.round DESC) rn "
            "FROM events e WHERE e.circuit IS NOT NULL AND TRIM(e.circuit)<>'') WHERE rn=1 ORDER BY circuit"
        ).fetchall()
        layouts = {str(r[0]): {"source": str(r[1]), "circuit_key": str(r[2])}
                   for r in conn.execute("SELECT event_id,source,circuit_key FROM circuit_layouts")}
    verification_path = PROJECT_ROOT / "static" / "tracks" / "official" / "verification.json"
    verified = json.loads(verification_path.read_text(encoding="utf-8")) if verification_path.is_file() else {}
    items = []
    for row in circuits:
        circuit, season, event_id = str(row[0]), int(row[1]), str(row[2])
        asset = track_asset_for_event(circuit, season)
        identity = circuit_identity_key(circuit)
        verified_record = verified.get(identity, {})
        bundled_path = PROJECT_ROOT / "static" / "tracks" / "official" / f"{identity}.webp"
        bundled_exists = bundled_path.is_file() and verified_record.get("status") == 200
        local_url = asset.get("official_local_url")
        local_path = PROJECT_ROOT / "static" / str(local_url).removeprefix("/static/") if local_url else None
        local_exists = bool(local_path and local_path.is_file())
        image_format = width = height = None
        if local_exists:
            with Image.open(local_path) as image:
                image_format, (width, height) = image.format, image.size
        svg_url = asset.get("unverified_svg_path")
        svg_path = PROJECT_ROOT / "static" / str(svg_url).removeprefix("/static/") if svg_url else None
        svg_exists = bool(svg_path and svg_path.is_file())
        status = str(verified_record.get("status", "NOT CHECKED"))
        external_status = (f"HTTP {status}; verified {verified_record.get('mime')} and decodable image"
                           if isinstance(verified_record.get("status"), int)
                           else f"UNAVAILABLE: {verified_record.get('error', 'not checked')}")
        external_ok = isinstance(verified_record.get("status"), int) and verified_record.get("status") == 200
        if local_exists:
            resolved_source = "Formula1.com verified local download"
        elif external_ok:
            resolved_source = "Formula1.com verified external image"
        elif event_id in layouts:
            resolved_source = "FastF1 GPS geometry"
        else:
            resolved_source = "unavailable"
        gps_exists = event_id in layouts
        gps_provider = "TIF1 / TracingInsights" if gps_exists and "TIF1" in layouts[event_id]["source"] else "FastF1"
        resolved_source = f"{gps_provider} GPS geometry" if gps_exists and not local_exists else resolved_source
        usable_external = bool(asset.get("official_map_url") and asset.get("official_map_usable", True) and external_ok)
        if not local_exists and usable_external:
            resolved_source = "Formula1.com verified external image"
        items.append({
            "circuit_label": circuit, "canonical_circuit_id": identity,
            "season_checked": season, "event_id": event_id,
            "local_image_path": local_url if local_exists else (f"/api/circuit-layout/{event_id}/svg" if gps_exists else None),
            "local_image_source": "Formula1.com verified download" if local_exists else (f"{gps_provider} GPS geometry" if gps_exists else None),
            "local_image_exists": local_exists or gps_exists,
            "bundled_verified_asset_path": f"/static/tracks/official/{identity}.webp" if bundled_exists else None,
            "bundled_verified_asset_exists": bundled_exists,
            "verified_official_local_asset": local_exists,
            "image_format": image_format or ("SVG" if gps_exists else None),
            "dimensions_px": ({"width": width, "height": height} if width and height else
                              {"width": 600, "height": 360} if gps_exists else None),
            "image_source": resolved_source,
            "external_image_url": asset.get("official_map_url"),
            "external_map_usable_for_season": asset.get("official_map_usable", True),
            "official_page": asset.get("official_map_page"),
            "external_source_status": external_status,
            "layout_version": asset.get("layout_version") or ("Existing SVG layout era metadata" if svg_exists else None),
            "unverified_legacy_svg_path": svg_url if svg_exists else None,
            "local_fallback": f"/api/circuit-layout/{event_id}/svg" if gps_exists else None,
            "local_fallback_exists": local_exists or gps_exists,
            "gps_layout_record_exists": gps_exists,
            "gps_layout_source": layouts.get(event_id, {}).get("source"),
            "status": asset.get("status", "UNAVAILABLE"),
            "reason": asset.get("reason"),
        })
    identities = sorted({item["canonical_circuit_id"] for item in items})
    verified_ids = {item["canonical_circuit_id"] for item in items if item["bundled_verified_asset_exists"]}
    gps_items = [item for item in items if item["gps_layout_record_exists"]]
    unresolved = sorted({item["canonical_circuit_id"] for item in items if not item["local_image_exists"] and item["image_source"] == "unavailable"})
    return {"display_label_count": len(items), "unique_circuit_count": len(identities),
            "verified_official_local_asset_count": len(verified_ids), "unique_circuits_with_verified_official_local_asset": sorted(verified_ids),
            "gps_layout_event_count": len(layouts),
            "unique_circuits_with_gps_layout_count": len({layout["circuit_key"] for layout in layouts.values()}),
            "display_labels_with_event_specific_gps_layout": len(gps_items),
            "unresolved_canonical_circuit_ids": unresolved, "circuits": items,
            "verification_method": "HTTP response, image MIME, Pillow decode, WebP format and dimensions; unique canonical circuit IDs only"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    payload = json.dumps(build_report(), indent=2, ensure_ascii=False)
    if args.output:
        args.output.write_text(payload + "\n", encoding="utf-8")
    print(payload)
