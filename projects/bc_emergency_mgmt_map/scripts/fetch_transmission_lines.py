#!/usr/bin/env python3
"""Manually refresh the locally cached BC transmission-line GeoJSON."""

import hashlib
import json
import math
from pathlib import Path

import requests


WFS_URL = "https://openmaps.gov.bc.ca/geo/pub/WHSE_BASEMAPPING.GBA_TRANSMISSION_LINES_SP/ows"
OUTPUT_PATH = Path(__file__).resolve().parents[1] / "data" / "transmission_lines.geojson"
PAGE_SIZE = 2000
REQUEST_TIMEOUT = (10, 120)
COORDINATE_PRECISION = 5
BC_BOUNDS = (-139.0, -114.0, 48.0, 60.0)
BASE_PARAMS = {
    "service": "WFS",
    "version": "2.0.0",
    "request": "GetFeature",
    "typeNames": "pub:WHSE_BASEMAPPING.GBA_TRANSMISSION_LINES_SP",
    "outputFormat": "application/json",
    "srsName": "EPSG:4326",
}


def is_position(value):
    return (
        isinstance(value, list)
        and len(value) >= 2
        and all(
            isinstance(value[index], (int, float))
            and not isinstance(value[index], bool)
            and math.isfinite(float(value[index]))
            for index in (0, 1)
        )
    )


def iter_positions(coordinates):
    if is_position(coordinates):
        yield coordinates
    elif isinstance(coordinates, list):
        for child in coordinates:
            yield from iter_positions(child)


def iter_geometry_positions(geometry):
    if geometry.get("type") == "GeometryCollection":
        for part in geometry.get("geometries", []):
            yield from iter_geometry_positions(part)
    else:
        yield from iter_positions(geometry.get("coordinates"))


def validate_collection(collection, allow_empty=False):
    if not isinstance(collection, dict) or collection.get("type") != "FeatureCollection":
        raise ValueError("WFS response is not a GeoJSON FeatureCollection")
    features = collection.get("features")
    if not isinstance(features, list):
        raise ValueError("WFS response does not contain a features array")
    if not features and not allow_empty:
        raise ValueError("WFS response contains no features")
    for feature in features:
        if not isinstance(feature, dict) or feature.get("type") != "Feature":
            raise ValueError("WFS response contains an invalid GeoJSON feature")
        geometry = feature.get("geometry")
        if not isinstance(geometry, dict):
            raise ValueError("WFS feature is missing a geometry")
        if geometry.get("type") not in {"LineString", "MultiLineString"}:
            raise ValueError(f"Unexpected transmission-line geometry: {geometry.get('type')}")
        if not any(iter_geometry_positions(geometry)):
            raise ValueError("WFS feature has empty or invalid coordinates")
    return features


def optional_int(value):
    if value in (None, "", "unknown"):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid WFS feature count: {value!r}") from exc
    return parsed if parsed >= 0 else None


def fetch_page(start_index):
    params = dict(BASE_PARAMS)
    params.update({"startIndex": start_index, "count": PAGE_SIZE})
    response = requests.get(
        WFS_URL,
        params=params,
        headers={"Accept": "application/json"},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    try:
        return response.json()
    except ValueError as exc:
        raise ValueError("WFS returned a non-JSON response") from exc


def fetch_all_features():
    features = []
    start_index = 0
    expected_total = None
    page_hashes = set()

    while True:
        collection = fetch_page(start_index)
        page = validate_collection(collection, allow_empty=bool(features))
        if not page:
            if expected_total is not None and len(features) < expected_total:
                raise ValueError(
                    f"WFS pagination ended after {len(features)} of {expected_total} features"
                )
            break

        page_hash = hashlib.sha256(
            json.dumps(page, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).digest()
        if page_hash in page_hashes:
            raise ValueError("WFS pagination repeated a page; refusing to save duplicate data")
        page_hashes.add(page_hash)
        features.extend(page)

        matched = optional_int(collection.get("numberMatched"))
        if matched is not None:
            if expected_total is not None and matched != expected_total:
                raise ValueError("WFS feature total changed between pages")
            expected_total = matched
            if len(features) >= expected_total:
                if len(features) != expected_total:
                    raise ValueError("WFS returned more features than its reported total")
                break
        elif len(page) < PAGE_SIZE:
            break

        start_index += len(page)

    if not features:
        raise ValueError("WFS returned no transmission-line features")
    return features


def coordinate_score(positions, swapped):
    lon_min, lon_max, lat_min, lat_max = BC_BOUNDS
    inside = 0
    for position in positions:
        first, second = float(position[0]), float(position[1])
        lon, lat = (second, first) if swapped else (first, second)
        if lon_min <= lon <= lon_max and lat_min <= lat <= lat_max:
            inside += 1
    return inside / len(positions)


def transform_coordinates(coordinates, swapped):
    if is_position(coordinates):
        transformed = list(coordinates)
        first = round(float(transformed[0]), COORDINATE_PRECISION)
        second = round(float(transformed[1]), COORDINATE_PRECISION)
        transformed[0], transformed[1] = (second, first) if swapped else (first, second)
        return transformed
    if isinstance(coordinates, list):
        return [transform_coordinates(child, swapped) for child in coordinates]
    raise ValueError("Invalid coordinate array in WFS response")


def normalize_coordinates(features):
    positions = [
        position
        for feature in features
        for position in iter_geometry_positions(feature["geometry"])
    ]
    if not positions:
        raise ValueError("No coordinates found in WFS response")

    original_score = coordinate_score(positions, swapped=False)
    swapped_score = coordinate_score(positions, swapped=True)
    swapped = swapped_score > original_score and swapped_score >= 0.5
    if max(original_score, swapped_score) < 0.5:
        raise ValueError(
            "Coordinates do not fall within the expected BC bounds; "
            f"original match={original_score:.1%}, swapped match={swapped_score:.1%}"
        )
    if swapped:
        print("WARNING: WFS coordinates appear to be lat/lon; swapping to lon/lat")

    for feature in features:
        geometry = feature["geometry"]
        if geometry.get("type") == "GeometryCollection":
            for part in geometry.get("geometries", []):
                part["coordinates"] = transform_coordinates(part.get("coordinates"), swapped)
        else:
            geometry["coordinates"] = transform_coordinates(geometry["coordinates"], swapped)

    normalized_positions = [
        position
        for feature in features
        for position in iter_geometry_positions(feature["geometry"])
    ]
    lons = [float(position[0]) for position in normalized_positions]
    lats = [float(position[1]) for position in normalized_positions]
    normalized_score = coordinate_score(normalized_positions, swapped=False)
    print(
        f"Coordinate bounds: lon {min(lons):.5f} to {max(lons):.5f}, "
        f"lat {min(lats):.5f} to {max(lats):.5f}"
    )
    print(f"Coordinates within rough BC bounds: {normalized_score:.1%}")
    if normalized_score < 0.8:
        print("WARNING: Some coordinates fall outside the rough BC bounds; retaining all features")


def save_features(features):
    output = {"type": "FeatureCollection", "features": features}
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = OUTPUT_PATH.with_suffix(OUTPUT_PATH.suffix + ".tmp")
    try:
        with temporary_path.open("w", encoding="utf-8") as output_file:
            json.dump(output, output_file, ensure_ascii=False, separators=(",", ":"))
            output_file.write("\n")
        temporary_path.replace(OUTPUT_PATH)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def main():
    try:
        features = fetch_all_features()
        normalize_coordinates(features)
        save_features(features)
    except (requests.exceptions.RequestException, ValueError, OSError) as exc:
        raise SystemExit(f"ERROR: Could not refresh transmission lines: {exc}") from exc

    print(f"Saved {len(features)} transmission-line features to {OUTPUT_PATH}")
    print(f"GeoJSON size: {OUTPUT_PATH.stat().st_size:,} bytes")
    print(f"Coordinate precision: {COORDINATE_PRECISION} decimal places")


if __name__ == "__main__":
    main()
