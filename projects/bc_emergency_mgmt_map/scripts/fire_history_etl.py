#!/usr/bin/env python3
"""Resumable ETL for the BC historical wildfire perimeter WFS dataset."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import os
import random
import re
import shutil
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

import geopandas as gpd
import numpy as np
import pandas as pd
import requests
from pyproj import CRS
from shapely.geometry import shape
from shapely.ops import transform as transform_geometry

LOGGER = logging.getLogger(__name__)

SCHEMA_VERSION = "1.0"
DATASET_NAME = "bc-wildfire-fire-perimeters-historical"
WFS_URL = "https://openmaps.gov.bc.ca/geo/pub/WHSE_LAND_AND_NATURAL_RESOURCE.PROT_HISTORICAL_FIRE_POLYS_SP/ows"
WFS_TYPE_NAME = "pub:WHSE_LAND_AND_NATURAL_RESOURCE.PROT_HISTORICAL_FIRE_POLYS_SP"
ARCGIS_YEAR_QUERY_URL = "https://delivery.maps.gov.bc.ca/arcgis/rest/services/whse/bcgw_pub_whse_land_and_natural_resource/MapServer/6/query"
USER_AGENT = "bc-emergency-mgmt-map-fire-history-etl/1.0 (+https://github.com/vanislekahuna/vanislekahuna.github.io)"
ANALYTICAL_EPSG = 3005
WEB_EPSG = 4326
DEFAULT_PAGE_SIZE = 500
DEFAULT_TIMEOUT = 60.0
DEFAULT_RETRIES = 3
DEFAULT_BACKOFF_FACTOR = 1.0
DEFAULT_MAX_BACKOFF = 30.0
DEFAULT_REQUEST_DELAY = 0.2
DEFAULT_SIMPLIFY_TOLERANCE = 10.0
DEFAULT_COORDINATE_PRECISION = 5
BC_ALBERS_BOUNDS = (0.0, 2_500_000.0, 0.0, 2_500_000.0)
BC_WGS84_BOUNDS = (-140.0, -113.0, 47.0, 61.0)
REQUIRED_SOURCE_FIELDS = (
    "FIRE_NUMBER",
    "VERSION_NUMBER",
    "FIRE_YEAR",
    "FIRE_SIZE_HECTARES",
    "OBJECTID",
    "FEATURE_AREA_SQM",
    "FEATURE_LENGTH_M",
    "SHAPE",
)
SOURCE_FIELD_ORDER = (
    "FIRE_NUMBER",
    "VERSION_NUMBER",
    "FIRE_YEAR",
    "FIRE_CAUSE",
    "FIRE_LABEL",
    "FIRE_SIZE_HECTARES",
    "SOURCE",
    "GPS_TRACK_DATE",
    "LOAD_DATE",
    "FIRE_DATE",
    "CREATION_METHOD",
    "FEATURE_CODE",
    "OBJECTID",
    "SE_ANNO_CAD_DATA",
    "FEATURE_AREA_SQM",
    "FEATURE_LENGTH_M",
)
INTEGER_FIELDS = ("FIRE_YEAR", "OBJECTID", "VERSION_NUMBER")
FLOAT_FIELDS = ("FIRE_SIZE_HECTARES", "FEATURE_AREA_SQM", "FEATURE_LENGTH_M")
DERIVED_FIELD_ORDER = (
    "calc_area_ha",
    "calc_length_m",
    "duplicate_fire_number",
    "duplicate_version",
)
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class EtlError(RuntimeError):
    """Base error for an ETL failure that should produce a nonzero exit."""


class ValidationError(EtlError):
    """Raised when source data fails schema, CRS, or geometry validation."""


class PaginationError(EtlError):
    """Raised when pagination is inconsistent or repeats data."""


class CacheError(EtlError):
    """Raised when a checkpoint or published partition is unsafe to use."""


@dataclass
class FetchResult:
    features: list[dict[str, Any]]
    source_epsg: int
    source_crs_name: str
    retrieval_timestamp: str
    query_parameters: dict[str, Any]
    checkpoint_path: Path
    from_checkpoint: bool = False


@dataclass
class YearPlan:
    year: int
    action: str
    reason: str
    restart_raw: bool = False
    processed_manifest: dict[str, Any] | None = None


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def atomic_write_bytes(path: Path, value: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_name = temporary.name
            temporary.write(value)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_name, path)
        temporary_name = None
    finally:
        if temporary_name and os.path.exists(temporary_name):
            os.unlink(temporary_name)


def atomic_write_json(path: Path, value: Any, *, compact: bool = False) -> None:
    if compact:
        serialized = canonical_json(value) + b"\n"
    else:
        serialized = (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    atomic_write_bytes(Path(path), serialized)


def read_json(path: Path) -> Any:
    try:
        with Path(path).open(encoding="utf-8") as source:
            return json.load(source)
    except (OSError, ValueError) as exc:
        raise CacheError(f"Could not read JSON file {path}: {exc}") from exc


def optional_int(value: Any, field_name: str) -> int | None:
    if value is None or value == "" or str(value).lower() == "unknown":
        return None
    if isinstance(value, bool):
        raise ValidationError(f"{field_name} must be an integer, got {value!r}")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{field_name} must be an integer, got {value!r}") from exc
    if isinstance(value, float) and not value.is_integer():
        raise ValidationError(f"{field_name} must be an integer, got {value!r}")
    if isinstance(value, str) and not re.fullmatch(r"[+-]?\d+", value.strip()):
        raise ValidationError(f"{field_name} must be an integer, got {value!r}")
    if parsed < 0:
        raise ValidationError(f"{field_name} must not be negative")
    return parsed


def required_int(value: Any, field_name: str, *, allow_none: bool = False) -> int | None:
    if (value is None or value == "") and allow_none:
        return None
    parsed = optional_int(value, field_name)
    if parsed is None:
        raise ValidationError(f"Missing required integer field {field_name}")
    return parsed


def parse_response_crs(collection: Mapping[str, Any]) -> tuple[int, str]:
    crs_value = collection.get("crs")
    if not isinstance(crs_value, Mapping):
        raise ValidationError("WFS response is missing its declared CRS")
    properties = crs_value.get("properties")
    name = properties.get("name") if isinstance(properties, Mapping) else None
    if not isinstance(name, str) or not name.strip():
        raise ValidationError("WFS response has an invalid CRS declaration")
    try:
        crs = CRS.from_user_input(name)
        epsg = crs.to_epsg()
    except Exception as exc:
        raise ValidationError(f"Could not parse WFS CRS {name!r}: {exc}") from exc
    if epsg is None:
        raise ValidationError(f"WFS CRS {name!r} does not identify an EPSG code")
    return int(epsg), name


def collection_features(collection: Any) -> list[dict[str, Any]]:
    if not isinstance(collection, Mapping) or collection.get("type") != "FeatureCollection":
        raise ValidationError("WFS response is not a GeoJSON FeatureCollection")
    features = collection.get("features")
    if not isinstance(features, list):
        raise ValidationError("WFS response does not contain a features array")
    for feature in features:
        if not isinstance(feature, dict) or feature.get("type") != "Feature":
            raise ValidationError("WFS response contains an invalid GeoJSON feature")
    return features


def feature_objectid(feature: Mapping[str, Any]) -> int:
    properties = feature.get("properties")
    if not isinstance(properties, Mapping):
        raise ValidationError("WFS feature is missing properties")
    return int(required_int(properties.get("OBJECTID"), "OBJECTID"))


def validate_feature_year(feature: Mapping[str, Any], year: int) -> None:
    properties = feature.get("properties")
    if not isinstance(properties, Mapping):
        raise ValidationError("WFS feature is missing properties")
    actual_year = required_int(properties.get("FIRE_YEAR"), "FIRE_YEAR")
    if actual_year != year:
        raise ValidationError(
            f"Year filter failed for OBJECTID {properties.get('OBJECTID')}: "
            f"requested {year}, received {actual_year}"
        )


def page_signature(collection: Mapping[str, Any]) -> str:
    value = {
        "features": collection.get("features"),
        "numberMatched": collection.get("numberMatched"),
        "crs": collection.get("crs"),
    }
    return sha256_bytes(canonical_json(value))


def parse_page(collection: Any, year: int) -> dict[str, Any]:
    features = collection_features(collection)
    source_epsg, source_crs_name = parse_response_crs(collection)
    expected_total = optional_int(collection.get("numberMatched"), "numberMatched")
    total_features = optional_int(collection.get("totalFeatures"), "totalFeatures")
    if expected_total is not None and total_features is not None and expected_total != total_features:
        raise PaginationError("WFS numberMatched and totalFeatures disagree")
    number_returned = optional_int(collection.get("numberReturned"), "numberReturned")
    if number_returned is not None and number_returned != len(features):
        raise PaginationError(
            f"WFS numberReturned={number_returned} but page contains {len(features)} features"
        )
    objectids: list[int] = []
    for feature in features:
        validate_feature_year(feature, year)
        objectids.append(feature_objectid(feature))
    if len(objectids) != len(set(objectids)):
        raise PaginationError("WFS page contains duplicate OBJECTID values")
    return {
        "features": features,
        "source_epsg": source_epsg,
        "source_crs_name": source_crs_name,
        "expected_total": expected_total if expected_total is not None else total_features,
        "objectids": objectids,
        "signature": page_signature(collection),
    }


class HttpClient:
    """Sequential HTTP client with bounded retries and exponential jitter."""

    def __init__(
        self,
        *,
        page_size: int = DEFAULT_PAGE_SIZE,
        timeout: float = DEFAULT_TIMEOUT,
        retries: int = DEFAULT_RETRIES,
        backoff_factor: float = DEFAULT_BACKOFF_FACTOR,
        max_backoff: float = DEFAULT_MAX_BACKOFF,
        request_delay: float = DEFAULT_REQUEST_DELAY,
        session: Any | None = None,
        sleep: Any = time.sleep,
        random_fn: Any = random.random,
    ) -> None:
        if page_size <= 0:
            raise ValueError("page_size must be positive")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        if retries < 0:
            raise ValueError("retries must not be negative")
        self.page_size = page_size
        self.timeout = (10, timeout)
        self.retries = retries
        self.backoff_factor = backoff_factor
        self.max_backoff = max_backoff
        self.request_delay = request_delay
        self.session = session or requests.Session()
        self.sleep = sleep
        self.random_fn = random_fn

    def _backoff(self, attempt: int, response: Any | None = None) -> None:
        delay = min(self.max_backoff, self.backoff_factor * (2**attempt))
        retry_after = None
        if response is not None:
            retry_after = response.headers.get("Retry-After")
        if retry_after:
            try:
                delay = min(self.max_backoff, max(delay, float(retry_after)))
            except ValueError:
                pass
        jittered = delay * (0.5 + 0.5 * float(self.random_fn()))
        LOGGER.warning("Retrying request in %.2f seconds (attempt %d)", jittered, attempt + 1)
        self.sleep(jittered)

    def request(self, url: str, params: Mapping[str, Any], *, accept: str = "application/json") -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": accept}
        for attempt in range(self.retries + 1):
            try:
                response = self.session.get(
                    url,
                    params=dict(params),
                    headers=headers,
                    timeout=self.timeout,
                )
            except (requests.Timeout, requests.ConnectionError) as exc:
                if attempt < self.retries:
                    self._backoff(attempt)
                    continue
                raise EtlError(f"Request failed after {attempt + 1} attempts: {exc}") from exc
            except requests.RequestException as exc:
                raise EtlError(f"Request failed: {exc}") from exc

            if response.status_code in RETRYABLE_STATUS_CODES and attempt < self.retries:
                self._backoff(attempt, response)
                continue
            try:
                response.raise_for_status()
            except requests.HTTPError as exc:
                raise EtlError(f"HTTP {response.status_code} from {url}: {exc}") from exc
            if self.request_delay:
                self.sleep(self.request_delay)
            return response
        raise EtlError("Request retry loop ended unexpectedly")

    def get_json(self, url: str, params: Mapping[str, Any]) -> Any:
        response = self.request(url, params)
        try:
            payload = response.json()
        except ValueError as exc:
            raise EtlError(f"Service returned non-JSON content from {url}") from exc
        if isinstance(payload, Mapping) and payload.get("error"):
            raise EtlError(f"Service error from {url}: {payload['error']}")
        return payload

    def base_query(self, year: int) -> dict[str, Any]:
        return {
            "service": "WFS",
            "request": "GetFeature",
            "version": "2.0.0",
            "typeNames": WFS_TYPE_NAME,
            "outputFormat": "application/json",
            "srsName": f"EPSG:{ANALYTICAL_EPSG}",
            "CQL_FILTER": f"FIRE_YEAR = {year}",
            "sortBy": "OBJECTID",
        }

    def fetch_page(self, year: int, offset: int, *, count: int | None = None) -> Any:
        params = self.base_query(year)
        params.update(
            {
                "startIndex": offset,
                "count": count if count is not None else self.page_size,
            }
        )
        return self.get_json(WFS_URL, params)

    def describe_schema(self) -> dict[str, str]:
        response = self.request(
            WFS_URL,
            {
                "service": "WFS",
                "request": "DescribeFeatureType",
                "version": "2.0.0",
                "typeNames": WFS_TYPE_NAME,
            },
            accept="application/xml",
        )
        try:
            root = ET.fromstring(response.content)
        except (ET.ParseError, TypeError) as exc:
            raise EtlError(f"WFS DescribeFeatureType returned invalid XML: {exc}") from exc
        fields: dict[str, str] = {}
        for extension in root.iter():
            if extension.tag.rsplit("}", 1)[-1] != "extension":
                continue
            for sequence in extension:
                if sequence.tag.rsplit("}", 1)[-1] != "sequence":
                    continue
                for element in sequence:
                    if element.tag.rsplit("}", 1)[-1] == "element" and element.get("name"):
                        fields[element.get("name")] = element.get("type", "")
        return fields


def validate_source_schema(fields: Mapping[str, str]) -> None:
    missing = [field for field in REQUIRED_SOURCE_FIELDS if field not in fields]
    if missing:
        raise ValidationError(f"WFS schema is missing required fields: {', '.join(missing)}")


def fetch_available_years(client: HttpClient) -> list[int]:
    """Use the small ArcGIS distinct-years metadata query, not feature ingestion."""
    payload = client.get_json(
        ARCGIS_YEAR_QUERY_URL,
        {
            "where": "1=1",
            "outFields": "FIRE_YEAR",
            "returnGeometry": "false",
            "returnDistinctValues": "true",
            "orderByFields": "FIRE_YEAR",
            "f": "json",
        },
    )
    if not isinstance(payload, Mapping) or not isinstance(payload.get("features"), list):
        raise ValidationError("ArcGIS year metadata response does not contain a features array")
    years = set()
    for feature in payload["features"]:
        if not isinstance(feature, Mapping) or not isinstance(feature.get("attributes"), Mapping):
            raise ValidationError("ArcGIS year metadata contains an invalid feature")
        years.add(int(required_int(feature["attributes"].get("FIRE_YEAR"), "FIRE_YEAR")))
    return sorted(years)


def _checkpoint_query(client: HttpClient, year: int) -> dict[str, Any]:
    query = client.base_query(year)
    query["count"] = client.page_size
    query["pagination"] = "startIndex/count with sortBy=OBJECTID"
    return query


def _new_checkpoint(client: HttpClient, year: int) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "dataset": DATASET_NAME,
        "fire_year": year,
        "source_endpoint": WFS_URL,
        "query_parameters": _checkpoint_query(client, year),
        "page_size": client.page_size,
        "retrieval_timestamp": utc_now(),
        "status": "in_progress",
        "next_offset": 0,
        "feature_count": 0,
        "expected_total": None,
        "source_epsg": None,
        "source_crs_name": None,
        "pages": [],
    }


def _validate_checkpoint(checkpoint: Any, client: HttpClient, year: int, raw_dir: Path) -> dict[str, Any]:
    if not isinstance(checkpoint, dict):
        raise CacheError(f"Invalid checkpoint in {raw_dir}")
    expected = {
        "schema_version": SCHEMA_VERSION,
        "dataset": DATASET_NAME,
        "fire_year": year,
        "source_endpoint": WFS_URL,
        "page_size": client.page_size,
    }
    for key, value in expected.items():
        if checkpoint.get(key) != value:
            raise CacheError(
                f"Checkpoint {key} does not match this run; use --force to rebuild {raw_dir}"
            )
    if checkpoint.get("status") not in {"in_progress", "complete"}:
        raise CacheError(f"Unknown checkpoint status in {raw_dir}")
    if not isinstance(checkpoint.get("pages"), list):
        raise CacheError(f"Checkpoint pages are invalid in {raw_dir}")
    return checkpoint


def _load_checkpoint_pages(
    checkpoint: Mapping[str, Any], raw_dir: Path, year: int
) -> tuple[list[dict[str, Any]], set[str], set[int], int | None, int, str]:
    pages_dir = raw_dir / "pages"
    entries = checkpoint["pages"]
    expected_names = {entry.get("file") for entry in entries}
    actual_names = {path.name for path in pages_dir.glob("page_*.json")} if pages_dir.exists() else set()
    if actual_names != expected_names:
        raise CacheError(
            f"Raw page files do not match checkpoint in {raw_dir}; use --force to rebuild"
        )
    features: list[dict[str, Any]] = []
    signatures: set[str] = set()
    objectids: set[int] = set()
    source_epsg = checkpoint.get("source_epsg")
    source_crs_name = checkpoint.get("source_crs_name")
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise CacheError(f"Invalid page entry in {raw_dir}")
        page_path = pages_dir / str(entry.get("file"))
        try:
            raw_bytes = page_path.read_bytes()
        except OSError as exc:
            raise CacheError(f"Could not read checkpoint page {page_path}: {exc}") from exc
        if sha256_bytes(raw_bytes) != entry.get("sha256"):
            raise CacheError(f"Checkpoint page checksum failed: {page_path}; use --force")
        try:
            payload = json.loads(raw_bytes)
        except ValueError as exc:
            raise CacheError(f"Checkpoint page is invalid JSON: {page_path}") from exc
        parsed = parse_page(payload, year)
        if parsed["signature"] != entry.get("signature"):
            raise CacheError(f"Checkpoint page signature failed: {page_path}")
        if parsed["signature"] in signatures:
            raise PaginationError("Checkpoint contains a repeated page")
        if source_epsg is None:
            source_epsg = parsed["source_epsg"]
            source_crs_name = parsed["source_crs_name"]
        elif parsed["source_epsg"] != source_epsg:
            raise PaginationError("Checkpoint pages declare different CRS values")
        for objectid in parsed["objectids"]:
            if objectid in objectids:
                raise PaginationError(f"Checkpoint repeats OBJECTID {objectid}")
            objectids.add(objectid)
        signatures.add(parsed["signature"])
        features.extend(parsed["features"])
    expected_total = optional_int(checkpoint.get("expected_total"), "expected_total")
    next_offset = int(required_int(checkpoint.get("next_offset"), "next_offset"))
    feature_count = int(required_int(checkpoint.get("feature_count"), "feature_count"))
    if feature_count != len(features) or next_offset != len(features):
        raise CacheError(f"Checkpoint counts do not match raw pages in {raw_dir}")
    if source_epsg is None and features:
        raise CacheError(f"Checkpoint has features but no CRS in {raw_dir}")
    return (
        features,
        signatures,
        objectids,
        expected_total,
        next_offset,
        str(source_crs_name or ""),
    )


def fetch_year(client: HttpClient, year: int, raw_dir: Path, *, force: bool = False) -> FetchResult:
    """Fetch one year, resuming only from checksum-verified raw checkpoints."""
    raw_dir = Path(raw_dir)
    checkpoint_path = raw_dir / "checkpoint.json"
    if force and raw_dir.exists():
        LOGGER.warning("Force requested; removing raw checkpoint directory %s", raw_dir)
        shutil.rmtree(raw_dir)
    checkpoint: dict[str, Any] | None = None
    if checkpoint_path.exists():
        checkpoint = _validate_checkpoint(read_json(checkpoint_path), client, year, raw_dir)
    elif raw_dir.exists() and any(raw_dir.iterdir()):
        raise CacheError(f"Raw directory {raw_dir} has no checkpoint; use --force to rebuild")

    if checkpoint is None:
        checkpoint = _new_checkpoint(client, year)
        atomic_write_json(checkpoint_path, checkpoint)
        features: list[dict[str, Any]] = []
        signatures: set[str] = set()
        objectids: set[int] = set()
        expected_total: int | None = None
        next_offset = 0
        source_epsg: int | None = None
        source_crs_name = ""
        retrieval_timestamp = checkpoint["retrieval_timestamp"]
    else:
        (
            features,
            signatures,
            objectids,
            expected_total,
            next_offset,
            source_crs_name,
        ) = _load_checkpoint_pages(checkpoint, raw_dir, year)
        source_epsg = checkpoint.get("source_epsg")
        retrieval_timestamp = checkpoint["retrieval_timestamp"]
        if checkpoint["status"] == "complete":
            return FetchResult(
                features=features,
                source_epsg=int(source_epsg) if source_epsg is not None else ANALYTICAL_EPSG,
                source_crs_name=source_crs_name,
                retrieval_timestamp=checkpoint.get("completed_timestamp") or retrieval_timestamp,
                query_parameters=checkpoint["query_parameters"],
                checkpoint_path=checkpoint_path,
                from_checkpoint=True,
            )

    pages_dir = raw_dir / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    while True:
        payload = client.fetch_page(year, next_offset)
        parsed = parse_page(payload, year)
        page = parsed["features"]
        page_total = parsed["expected_total"]
        if expected_total is not None and page_total is not None and page_total != expected_total:
            raise PaginationError(
                f"WFS total changed during pagination: {expected_total} -> {page_total}; retry the partition"
            )
        if expected_total is None:
            expected_total = page_total
        if source_epsg is None:
            source_epsg = parsed["source_epsg"]
            source_crs_name = parsed["source_crs_name"]
        elif parsed["source_epsg"] != source_epsg:
            raise PaginationError("WFS pages declare different CRS values")
        if parsed["signature"] in signatures:
            raise PaginationError(f"WFS repeated a page at offset {next_offset}")
        for objectid in parsed["objectids"]:
            if objectid in objectids:
                raise PaginationError(f"WFS repeated OBJECTID {objectid} across pages")
        if expected_total == 0 and page:
            raise PaginationError("WFS reported zero matches but returned features")
        if not page:
            if expected_total is not None and len(features) < expected_total:
                raise PaginationError(
                    f"WFS ended after {len(features)} of {expected_total} features"
                )
            checkpoint.update(
                {
                    "status": "complete",
                    "next_offset": next_offset,
                    "feature_count": len(features),
                    "expected_total": expected_total,
                    "source_epsg": source_epsg,
                    "source_crs_name": source_crs_name,
                    "completed_timestamp": utc_now(),
                }
            )
            atomic_write_json(checkpoint_path, checkpoint)
            break

        if expected_total is not None and len(features) + len(page) > expected_total:
            raise PaginationError(
                f"WFS returned more than reported total {expected_total}"
            )
        page_name = f"page_{next_offset:012d}.json"
        page_path = pages_dir / page_name
        atomic_write_json(page_path, payload, compact=True)
        entry = {
            "file": page_name,
            "offset": next_offset,
            "feature_count": len(page),
            "sha256": sha256_file(page_path),
            "signature": parsed["signature"],
        }
        checkpoint["pages"].append(entry)
        features.extend(page)
        signatures.add(parsed["signature"])
        objectids.update(parsed["objectids"])
        next_offset += len(page)
        complete = expected_total is not None and len(features) >= expected_total
        if expected_total is None and len(page) < client.page_size:
            complete = True
        checkpoint.update(
            {
                "status": "complete" if complete else "in_progress",
                "next_offset": next_offset,
                "feature_count": len(features),
                "expected_total": expected_total,
                "source_epsg": source_epsg,
                "source_crs_name": source_crs_name,
            }
        )
        if complete:
            checkpoint["completed_timestamp"] = utc_now()
        atomic_write_json(checkpoint_path, checkpoint)
        if complete:
            break

    return FetchResult(
        features=features,
        source_epsg=int(source_epsg) if source_epsg is not None else ANALYTICAL_EPSG,
        source_crs_name=source_crs_name,
        retrieval_timestamp=checkpoint.get("completed_timestamp") or retrieval_timestamp,
        query_parameters=checkpoint["query_parameters"],
        checkpoint_path=checkpoint_path,
        from_checkpoint=False,
    )


def _empty_geometry_json(geometry: Any) -> bool:
    if geometry is None:
        return True
    if not isinstance(geometry, Mapping):
        return False
    if geometry.get("type") == "GeometryCollection":
        return not geometry.get("geometries")
    coordinates = geometry.get("coordinates")
    return coordinates is not None and not coordinates


def _bounds_for_epsg(epsg: int) -> tuple[float, float, float, float]:
    if epsg == ANALYTICAL_EPSG:
        return BC_ALBERS_BOUNDS
    if epsg == WEB_EPSG:
        return BC_WGS84_BOUNDS
    raise ValidationError(f"No BC bounds check is configured for EPSG:{epsg}")


def validate_geometry_bounds(geometry: Any, epsg: int, *, context: str = "geometry") -> None:
    if geometry is None or geometry.is_empty:
        return
    bounds = geometry.bounds
    if not all(math.isfinite(float(value)) for value in bounds):
        raise ValidationError(f"Non-finite coordinates in {context}")
    xmin, xmax, ymin, ymax = _bounds_for_epsg(epsg)
    minx, miny, maxx, maxy = bounds
    if minx < xmin or maxx > xmax or miny < ymin or maxy > ymax:
        raise ValidationError(
            f"Suspicious coordinates or axis order in {context}: bounds={bounds}, "
            f"expected EPSG:{epsg} screening envelope={(xmin, ymin, xmax, ymax)}"
        )


def _normalize_properties(properties: Mapping[str, Any], year: int) -> tuple[dict[str, Any], int]:
    normalized = dict(properties)
    normalized["FIRE_YEAR"] = year
    fire_number = normalized.get("FIRE_NUMBER")
    if fire_number is None or not str(fire_number).strip():
        raise ValidationError(f"Missing FIRE_NUMBER for OBJECTID {normalized.get('OBJECTID')}")
    normalized["FIRE_NUMBER"] = str(fire_number).strip()
    normalized["OBJECTID"] = required_int(normalized.get("OBJECTID"), "OBJECTID")
    normalized["VERSION_NUMBER"] = required_int(
        normalized.get("VERSION_NUMBER"), "VERSION_NUMBER", allow_none=True
    )
    for field in FLOAT_FIELDS:
        value = normalized.get(field)
        if value is None or value == "":
            normalized[field] = None
            continue
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise ValidationError(f"Invalid {field} for OBJECTID {normalized['OBJECTID']}: {value!r}") from exc
        if not math.isfinite(number):
            raise ValidationError(f"Non-finite {field} for OBJECTID {normalized['OBJECTID']}")
        normalized[field] = number
    non_scalar_count = 0
    for key, value in list(normalized.items()):
        if isinstance(value, (dict, list)):
            normalized[key] = json.dumps(value, sort_keys=True, ensure_ascii=False)
            non_scalar_count += 1
    return normalized, non_scalar_count


def features_to_geodataframe(
    features: Sequence[Mapping[str, Any]],
    year: int,
    source_epsg: int,
) -> tuple[gpd.GeoDataFrame, dict[str, Any]]:
    """Map source features without dropping rows, versions, or source attributes."""
    records: list[dict[str, Any]] = []
    objectids: set[int] = set()
    empty_count = 0
    invalid_count = 0
    repaired_count = 0
    unresolved_count = 0
    non_scalar_count = 0

    for index, feature in enumerate(features):
        validate_feature_year(feature, year)
        objectid = feature_objectid(feature)
        if objectid in objectids:
            raise ValidationError(f"Duplicate OBJECTID {objectid} cannot be stored safely")
        objectids.add(objectid)
        properties = feature.get("properties")
        if not isinstance(properties, Mapping):
            raise ValidationError(f"Feature {index} is missing properties")
        normalized, non_scalar = _normalize_properties(properties, year)
        non_scalar_count += non_scalar
        raw_geometry = feature.get("geometry")
        context = f"OBJECTID={objectid} FIRE_NUMBER={normalized['FIRE_NUMBER']}"
        if _empty_geometry_json(raw_geometry):
            geometry = None
            empty_count += 1
        else:
            try:
                geometry = shape(raw_geometry)
            except Exception as exc:
                raise ValidationError(f"Malformed geometry for {context}: {exc}") from exc
            if geometry.is_empty:
                geometry = None
                empty_count += 1
            else:
                if geometry.geom_type not in {"Polygon", "MultiPolygon"}:
                    raise ValidationError(f"Unexpected geometry type {geometry.geom_type} for {context}")
                validate_geometry_bounds(geometry, source_epsg, context=context)
                if not geometry.is_valid:
                    invalid_count += 1
                    LOGGER.warning("Repairing invalid geometry for %s using buffer(0)", context)
                    try:
                        repaired = geometry.buffer(0)
                        if repaired.is_empty:
                            unresolved_count += 1
                            geometry = None
                        elif repaired.geom_type not in {"Polygon", "MultiPolygon"}:
                            unresolved_count += 1
                            geometry = None
                            LOGGER.warning("buffer(0) returned non-polygonal geometry for %s; retaining attributes with null geometry", context)
                        else:
                            geometry = repaired
                            repaired_count += 1
                            validate_geometry_bounds(geometry, source_epsg, context=context)
                    except Exception as exc:
                        unresolved_count += 1
                        geometry = None
                        LOGGER.warning("Could not repair geometry for %s: %s; retaining attributes with null geometry", context, exc)
        normalized["geometry"] = geometry
        records.append(normalized)

    if records:
        frame = gpd.GeoDataFrame(records, geometry="geometry", crs=CRS.from_epsg(source_epsg))
    else:
        frame = gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=CRS.from_epsg(source_epsg))
    for field in SOURCE_FIELD_ORDER:
        if field not in frame.columns:
            frame[field] = None
    extra_fields = [
        column
        for column in frame.columns
        if column not in set(SOURCE_FIELD_ORDER) | {"geometry"}
    ]
    frame = frame[list(SOURCE_FIELD_ORDER) + extra_fields + ["geometry"]]
    if source_epsg != ANALYTICAL_EPSG:
        frame = frame.to_crs(epsg=ANALYTICAL_EPSG)
    for field in INTEGER_FIELDS:
        frame[field] = pd.array(frame[field], dtype="Int64")
    for field in FLOAT_FIELDS:
        frame[field] = pd.to_numeric(frame[field], errors="raise").astype("float64")
    for index, row in frame.iterrows():
        validate_geometry_bounds(
            row.geometry,
            ANALYTICAL_EPSG,
            context=f"OBJECTID={row.get('OBJECTID')} FIRE_NUMBER={row.get('FIRE_NUMBER')}",
        )
    if frame.empty:
        frame["calc_area_ha"] = pd.Series(dtype="float64")
        frame["calc_length_m"] = pd.Series(dtype="float64")
        frame["duplicate_fire_number"] = pd.Series(dtype="bool")
        frame["duplicate_version"] = pd.Series(dtype="bool")
    else:
        frame["calc_area_ha"] = frame.geometry.area / 10000.0
        frame["calc_length_m"] = frame.geometry.length
        duplicate_fire = frame.duplicated(subset=["FIRE_YEAR", "FIRE_NUMBER"], keep=False)
        duplicate_version = frame.duplicated(
            subset=["FIRE_YEAR", "FIRE_NUMBER", "VERSION_NUMBER"], keep=False
        )
        frame["duplicate_fire_number"] = duplicate_fire
        frame["duplicate_version"] = duplicate_version
    frame = frame[
        list(SOURCE_FIELD_ORDER)
        + extra_fields
        + list(DERIVED_FIELD_ORDER)
        + ["geometry"]
    ]

    area_mismatch = 0
    length_mismatch = 0
    if not frame.empty:
        calculated_area = frame["calc_area_ha"] * 10000.0
        source_area = pd.to_numeric(frame["FEATURE_AREA_SQM"], errors="coerce")
        area_mask = source_area.notna() & calculated_area.notna()
        area_mismatch = int(
            (
                (source_area[area_mask] - calculated_area[area_mask]).abs()
                > np.maximum(1.0, source_area[area_mask].abs() * 0.01)
            ).sum()
        )
        calculated_length = frame["calc_length_m"]
        source_length = pd.to_numeric(frame["FEATURE_LENGTH_M"], errors="coerce")
        length_mask = source_length.notna() & calculated_length.notna()
        length_mismatch = int(
            (
                (source_length[length_mask] - calculated_length[length_mask]).abs()
                > np.maximum(1.0, source_length[length_mask].abs() * 0.01)
            ).sum()
        )
    bounds = None
    if not frame.empty and frame.geometry.notna().any():
        bounds = [float(value) for value in frame.total_bounds]
    validation = {
        "status": "passed",
        "feature_count": int(len(frame)),
        "source_feature_count": int(len(features)),
        "empty_geometry_count": int(empty_count),
        "invalid_geometry_count": int(invalid_count),
        "repaired_geometry_count": int(repaired_count),
        "unresolved_invalid_geometry_count": int(unresolved_count),
        "duplicate_fire_number_rows": int(frame["duplicate_fire_number"].sum()) if not frame.empty else 0,
        "duplicate_version_rows": int(frame["duplicate_version"].sum()) if not frame.empty else 0,
        "non_scalar_attribute_count": int(non_scalar_count),
        "area_mismatch_count": area_mismatch,
        "length_mismatch_count": length_mismatch,
        "coordinate_bounds_epsg_3005": bounds,
        "original_epsg": int(source_epsg),
        "stored_epsg": ANALYTICAL_EPSG,
    }
    warning_fields = (
        "empty_geometry_count",
        "invalid_geometry_count",
        "unresolved_invalid_geometry_count",
        "duplicate_fire_number_rows",
        "duplicate_version_rows",
        "area_mismatch_count",
        "length_mismatch_count",
    )
    if any(validation[field] for field in warning_fields):
        validation["status"] = "passed_with_warnings"
    return frame, validation


def _round_geometry(geometry: Any, precision: int) -> Any:
    if geometry is None or geometry.is_empty:
        return geometry

    def round_xy(x: Any, y: Any, z: Any = None) -> tuple[Any, Any]:
        return np.round(x, precision), np.round(y, precision)

    return transform_geometry(round_xy, geometry)


def geodataframe_to_web(
    frame: gpd.GeoDataFrame,
    *,
    tolerance: float = DEFAULT_SIMPLIFY_TOLERANCE,
    precision: int = DEFAULT_COORDINATE_PRECISION,
) -> tuple[gpd.GeoDataFrame, dict[str, Any]]:
    """Create a simplified, rounded EPSG:4326 copy while retaining analytical geometry."""
    if frame.crs is None:
        raise ValidationError("Analytical GeoDataFrame has no CRS")
    analytical = frame.to_crs(epsg=ANALYTICAL_EPSG) if frame.crs.to_epsg() != ANALYTICAL_EPSG else frame.copy()
    simplified_geometries = []
    empty_count = 0
    invalid_count = 0
    unresolved_count = 0
    for geometry in analytical.geometry:
        if geometry is None or geometry.is_empty:
            simplified_geometries.append(geometry)
            continue
        simplified = geometry.simplify(tolerance, preserve_topology=True)
        if simplified.is_empty:
            empty_count += 1
            simplified_geometries.append(None)
            continue
        if not simplified.is_valid or simplified.geom_type not in {"Polygon", "MultiPolygon"}:
            invalid_count += 1
            LOGGER.warning("Simplification produced an invalid or non-polygonal web geometry; applying buffer(0)")
            simplified = simplified.buffer(0)
        if simplified.is_empty or simplified.geom_type not in {"Polygon", "MultiPolygon"}:
            unresolved_count += 1
            simplified = None
        simplified_geometries.append(simplified)
    analytical["geometry"] = simplified_geometries
    web = analytical.to_crs(epsg=WEB_EPSG)
    web["geometry"] = [_round_geometry(geometry, precision) for geometry in web.geometry]
    for index, row in web.iterrows():
        validate_geometry_bounds(
            row.geometry,
            WEB_EPSG,
            context=f"web OBJECTID={row.get('OBJECTID')} FIRE_NUMBER={row.get('FIRE_NUMBER')}",
        )
    validation = {
        "status": "passed_with_warnings" if empty_count or invalid_count or unresolved_count else "passed",
        "feature_count": int(len(web)),
        "simplify_tolerance_m": float(tolerance),
        "simplify_preserve_topology": True,
        "coordinate_precision_decimals": int(precision),
        "web_empty_geometry_count": int(empty_count),
        "web_invalid_geometry_count": int(invalid_count),
        "web_unresolved_geometry_count": int(unresolved_count),
        "original_epsg": ANALYTICAL_EPSG,
        "stored_epsg": WEB_EPSG,
    }
    return web, validation


def publish_partition(
    frame: gpd.GeoDataFrame,
    partition_dir: Path,
    manifest: Mapping[str, Any],
) -> dict[str, Any]:
    """Publish a complete directory and manifest, preserving any prior valid partition on failure."""
    if frame.crs is None:
        raise ValidationError("Cannot publish a GeoDataFrame without a declared CRS")
    stored_crs = manifest.get("stored_crs")
    if stored_crs and frame.crs.to_epsg() != CRS.from_user_input(stored_crs).to_epsg():
        raise ValidationError(
            f"GeoDataFrame CRS {frame.crs} does not match manifest stored_crs {stored_crs}"
        )
    partition_dir = Path(partition_dir)
    partition_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(
        tempfile.mkdtemp(prefix=f".{partition_dir.name}.staging-", dir=partition_dir.parent)
    )
    backup: Path | None = None
    published = False
    try:
        data_path = staging / "data.parquet"
        frame.to_parquet(data_path, index=False, compression="snappy")
        completed_manifest = copy.deepcopy(dict(manifest))
        completed_manifest["status"] = "complete"
        completed_manifest["files"] = {
            "data.parquet": {
                "sha256": sha256_file(data_path),
                "bytes": data_path.stat().st_size,
            }
        }
        atomic_write_json(staging / "manifest.json", completed_manifest)
        if partition_dir.exists():
            backup = partition_dir.with_name(f".{partition_dir.name}.backup-{uuid.uuid4().hex}")
            os.replace(partition_dir, backup)
        os.replace(staging, partition_dir)
        published = True
        if backup is not None and backup.exists():
            shutil.rmtree(backup)
        return completed_manifest
    except Exception:
        if backup is not None and backup.exists() and not partition_dir.exists():
            os.replace(backup, partition_dir)
            backup = None
        raise
    finally:
        if staging.exists():
            shutil.rmtree(staging)
        if published and backup is not None and backup.exists():
            shutil.rmtree(backup)


def partition_dir(output_dir: Path, kind: str, year: int) -> Path:
    if kind not in {"processed", "web"}:
        raise ValueError("kind must be processed or web")
    return Path(output_dir) / kind / f"fire_year={year}"


def inspect_partition(path: Path, *, verify_checksum: bool = True) -> dict[str, Any]:
    path = Path(path)
    if not path.exists():
        return {"status": "missing", "path": str(path)}
    manifest_path = path / "manifest.json"
    if not manifest_path.exists():
        return {"status": "incomplete", "path": str(path), "error": "manifest.json is missing"}
    try:
        manifest = read_json(manifest_path)
        if not isinstance(manifest, Mapping):
            raise CacheError("manifest must contain a JSON object")
        if manifest.get("status") != "complete":
            raise CacheError("manifest status is not complete")
        if manifest.get("schema_version") != SCHEMA_VERSION:
            raise CacheError("manifest schema version is unsupported")
        match = re.fullmatch(r"fire_year=(\d+)", path.name)
        if not match or int(match.group(1)) != int(manifest.get("fire_year")):
            raise CacheError("manifest fire year does not match its directory")
        file_info = manifest.get("files", {}).get("data.parquet")
        if not isinstance(file_info, Mapping):
            raise CacheError("manifest has no data.parquet integrity entry")
        data_path = path / "data.parquet"
        if not data_path.exists():
            raise CacheError("data.parquet is missing")
        if int(file_info.get("bytes", -1)) != data_path.stat().st_size:
            raise CacheError("data.parquet size does not match manifest")
        if verify_checksum and sha256_file(data_path) != file_info.get("sha256"):
            raise CacheError("data.parquet checksum does not match manifest")
        return {"status": "valid", "path": str(path), "manifest": manifest}
    except (CacheError, TypeError, ValueError, OSError) as exc:
        return {"status": "corrupt", "path": str(path), "error": str(exc)}


def cached_partitions(output_dir: Path, kind: str) -> list[dict[str, Any]]:
    root = Path(output_dir) / kind
    if not root.exists():
        return []
    partitions = []
    for path in sorted(root.glob("fire_year=*")):
        if not path.is_dir() or not re.fullmatch(r"fire_year=\d+", path.name):
            continue
        result = inspect_partition(path, verify_checksum=True)
        result["fire_year"] = int(path.name.split("=", 1)[1])
        partitions.append(result)
    return partitions


def manifest_is_stale(manifest: Mapping[str, Any], stale_days: float | None, *, now: datetime | None = None) -> bool:
    if stale_days is None:
        return False
    value = manifest.get("retrieval_timestamp")
    if not isinstance(value, str):
        return True
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        current = now or datetime.now(timezone.utc)
        return (current - timestamp).total_seconds() > stale_days * 86400
    except (TypeError, ValueError):
        return True


def plan_years(
    years: Sequence[int],
    output_dir: Path,
    *,
    stale_days: float | None = None,
    force: bool = False,
) -> list[YearPlan]:
    plans: list[YearPlan] = []
    for year in years:
        processed = inspect_partition(partition_dir(output_dir, "processed", year))
        web = inspect_partition(partition_dir(output_dir, "web", year))
        for candidate in (processed, web):
            if candidate["status"] in {"corrupt", "incomplete"} and not force:
                raise CacheError(
                    f"Partition {candidate['path']} is {candidate['status']}: {candidate.get('error')}; "
                    "use --force to rebuild"
                )
        processed_manifest = processed.get("manifest")
        processed_stale = bool(
            processed_manifest and manifest_is_stale(processed_manifest, stale_days)
        )
        web_stale = bool(web.get("manifest") and manifest_is_stale(web["manifest"], stale_days))
        if force:
            plans.append(YearPlan(year, "fetch", "forced", restart_raw=True))
        elif processed["status"] == "missing":
            plans.append(YearPlan(year, "fetch", "missing processed partition"))
        elif processed_stale:
            plans.append(YearPlan(year, "fetch", "stale processed partition", restart_raw=True))
        elif web["status"] == "missing" or web_stale:
            plans.append(
                YearPlan(
                    year,
                    "web_only",
                    "missing or stale web partition",
                    processed_manifest=processed_manifest,
                )
            )
        else:
            plans.append(YearPlan(year, "skip", "valid current partitions", processed_manifest=processed_manifest))
    return plans


def _base_manifest(
    year: int,
    result: FetchResult,
    *,
    stored_epsg: int,
    validation: Mapping[str, Any],
) -> dict[str, Any]:
    checkpoint_info: dict[str, Any] = {"path": f"raw/fire_year={year}/checkpoint.json"}
    if result.checkpoint_path.exists():
        checkpoint_info["sha256"] = sha256_file(result.checkpoint_path)
    else:
        checkpoint_info["available"] = False
    return {
        "schema_version": SCHEMA_VERSION,
        "dataset": DATASET_NAME,
        "fire_year": int(year),
        "source": {
            "api": "WFS 2.0.0 GeoJSON",
            "endpoint": WFS_URL,
            "type_name": WFS_TYPE_NAME,
            "query_parameters": result.query_parameters,
            "metadata_endpoint": WFS_URL,
        },
        "retrieval_timestamp": result.retrieval_timestamp,
        "feature_count": int(len(result.features)),
        "original_crs": {
            "epsg": int(result.source_epsg),
            "name": result.source_crs_name,
        },
        "stored_crs": f"EPSG:{stored_epsg}",
        "schema": {
            "version": SCHEMA_VERSION,
            "source_fields": list(SOURCE_FIELD_ORDER),
            "derived_fields": list(DERIVED_FIELD_ORDER),
            "mapping": {
                "FIRE_YEAR": "integer partition key; required to equal requested year",
                "FIRE_NUMBER": "string fire identifier; retained",
                "VERSION_NUMBER": "nullable integer; all versions retained",
                "OBJECTID": "integer source row identifier; duplicates rejected",
                "FIRE_SIZE_HECTARES": "source-reported hectares; retained",
                "FEATURE_AREA_SQM": "source-reported square metres; retained",
                "FEATURE_LENGTH_M": "source-reported metres; retained",
                "calc_area_ha": "geometry.area / 10000 in EPSG:3005",
                "calc_length_m": "geometry.length in EPSG:3005",
            },
        },
        "validation": dict(validation),
        "raw_checkpoint": checkpoint_info,
    }


def process_and_publish(
    result: FetchResult,
    output_dir: Path,
    year: int,
    *,
    simplify_tolerance: float = DEFAULT_SIMPLIFY_TOLERANCE,
    coordinate_precision: int = DEFAULT_COORDINATE_PRECISION,
) -> tuple[dict[str, Any], dict[str, Any]]:
    frame, validation = features_to_geodataframe(result.features, year, result.source_epsg)
    processed_manifest = _base_manifest(
        year,
        result,
        stored_epsg=ANALYTICAL_EPSG,
        validation=validation,
    )
    processed = publish_partition(
        frame,
        partition_dir(output_dir, "processed", year),
        processed_manifest,
    )
    web, web_validation = geodataframe_to_web(
        frame,
        tolerance=simplify_tolerance,
        precision=coordinate_precision,
    )
    web_manifest = _base_manifest(
        year,
        result,
        stored_epsg=WEB_EPSG,
        validation=web_validation,
    )
    web_manifest["analytical_manifest_sha256"] = sha256_file(
        partition_dir(output_dir, "processed", year) / "manifest.json"
    )
    web_manifest["simplification"] = {
        "tolerance_m": float(simplify_tolerance),
        "preserve_topology": True,
        "coordinate_precision_decimals": int(coordinate_precision),
        "method": "Shapely simplify in EPSG:3005, transform to EPSG:4326, round x/y",
    }
    web_published = publish_partition(
        web,
        partition_dir(output_dir, "web", year),
        web_manifest,
    )
    return processed, web_published


def rebuild_web_from_processed(
    output_dir: Path,
    year: int,
    processed_manifest: Mapping[str, Any],
    *,
    simplify_tolerance: float = DEFAULT_SIMPLIFY_TOLERANCE,
    coordinate_precision: int = DEFAULT_COORDINATE_PRECISION,
) -> dict[str, Any]:
    processed_path = partition_dir(output_dir, "processed", year)
    frame = gpd.read_parquet(processed_path / "data.parquet")
    if frame.crs is None or frame.crs.to_epsg() != ANALYTICAL_EPSG:
        raise CacheError(f"Processed partition {processed_path} is not EPSG:{ANALYTICAL_EPSG}")
    web, validation = geodataframe_to_web(
        frame,
        tolerance=simplify_tolerance,
        precision=coordinate_precision,
    )
    result = FetchResult(
        features=[],
        source_epsg=int(processed_manifest["original_crs"]["epsg"]),
        source_crs_name=processed_manifest["original_crs"].get("name", ""),
        retrieval_timestamp=processed_manifest["retrieval_timestamp"],
        query_parameters=processed_manifest["source"]["query_parameters"],
        checkpoint_path=Path(processed_manifest["raw_checkpoint"]["path"]),
    )
    manifest = _base_manifest(
        year,
        result,
        stored_epsg=WEB_EPSG,
        validation=validation,
    )
    manifest["feature_count"] = int(len(frame))
    manifest["analytical_manifest_sha256"] = sha256_file(processed_path / "manifest.json")
    manifest["simplification"] = {
        "tolerance_m": float(simplify_tolerance),
        "preserve_topology": True,
        "coordinate_precision_decimals": int(coordinate_precision),
        "method": "Shapely simplify in EPSG:3005, transform to EPSG:4326, round x/y",
    }
    return publish_partition(web, partition_dir(output_dir, "web", year), manifest)


def ensure_output_directories(output_dir: Path) -> None:
    for name in ("raw", "processed", "web", "aggregates"):
        (Path(output_dir) / name).mkdir(parents=True, exist_ok=True)
