from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

import fire_history_etl as etl
import fetch_fire_history as cli
sys.path.insert(0, str(PROJECT_ROOT / "src"))
import utils as app_utils


def make_feature(
    objectid: int = 1,
    *,
    year: int = 2020,
    number: str = "C0001",
    version: int | None = 2020010101,
    geometry: dict | None = None,
    **overrides,
) -> dict:
    if geometry is None:
        geometry = {
            "type": "Polygon",
            "coordinates": [[
                [1_000_000.0, 1_000_000.0],
                [1_001_000.0, 1_000_000.0],
                [1_001_000.0, 1_001_000.0],
                [1_000_000.0, 1_001_000.0],
                [1_000_000.0, 1_000_000.0],
            ]],
        }
    properties = {
        "FIRE_NUMBER": number,
        "VERSION_NUMBER": version,
        "FIRE_YEAR": year,
        "FIRE_CAUSE": "Person",
        "FIRE_LABEL": f"{year}-{number}",
        "FIRE_SIZE_HECTARES": 100.0,
        "SOURCE": "test",
        "GPS_TRACK_DATE": "2020-01-01Z",
        "LOAD_DATE": "2020-01-02Z",
        "FIRE_DATE": "2020-01-01Z",
        "CREATION_METHOD": "test",
        "FEATURE_CODE": "JA70003000",
        "OBJECTID": objectid,
        "SE_ANNO_CAD_DATA": None,
        "FEATURE_AREA_SQM": 1_000_000.0,
        "FEATURE_LENGTH_M": 4_000.0,
    }
    properties.update(overrides)
    return {
        "type": "Feature",
        "id": f"test.{objectid}",
        "geometry": geometry,
        "properties": properties,
    }


def collection(features: list[dict], *, matched: int | None = None, epsg: int = 3005) -> dict:
    return {
        "type": "FeatureCollection",
        "features": features,
        "numberMatched": len(features) if matched is None else matched,
        "numberReturned": len(features),
        "totalFeatures": len(features) if matched is None else matched,
        "crs": {
            "type": "name",
            "properties": {"name": f"urn:ogc:def:crs:EPSG::{epsg}"},
        },
    }


class FakeResponse:
    def __init__(self, payload=None, *, status=200, content: bytes | None = None, headers=None):
        self.payload = payload
        self.status_code = status
        self.content = content if content is not None else json.dumps(payload).encode()
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, *, params, headers, timeout):
        self.calls.append({"url": url, "params": dict(params), "headers": headers, "timeout": timeout})
        if not self.responses:
            raise AssertionError("Unexpected extra request")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if callable(response):
            return response(url, params)
        return response


def make_client(session, *, page_size=2, retries=0, sleep=None):
    return etl.HttpClient(
        page_size=page_size,
        timeout=12,
        retries=retries,
        backoff_factor=1,
        max_backoff=5,
        request_delay=0,
        session=session,
        sleep=sleep or (lambda _: None),
        random_fn=lambda: 0.5,
    )


def result_for(features, raw_path: Path, *, epsg=3005):
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_path.write_text("{}\n", encoding="utf-8")
    return etl.FetchResult(
        features=list(features),
        source_epsg=epsg,
        source_crs_name=f"urn:ogc:def:crs:EPSG::{epsg}",
        retrieval_timestamp="2026-01-01T00:00:00Z",
        query_parameters={"CQL_FILTER": "FIRE_YEAR = 2020"},
        checkpoint_path=raw_path,
    )


class HttpAndPaginationTests(unittest.TestCase):
    def test_pagination_terminates_and_complete_checkpoint_is_reused(self):
        with tempfile.TemporaryDirectory() as temporary:
            raw = Path(temporary) / "raw"
            session = FakeSession([
                FakeResponse(collection([make_feature(1), make_feature(2)], matched=3)),
                FakeResponse(collection([make_feature(3)], matched=3)),
            ])
            client = make_client(session, page_size=2)
            result = etl.fetch_year(client, 2020, raw)
            self.assertEqual(len(result.features), 3)
            self.assertEqual([call["params"]["startIndex"] for call in session.calls], [0, 2])
            self.assertEqual(json.loads((raw / "checkpoint.json").read_text())["status"], "complete")

            no_network = FakeSession([])
            resumed = etl.fetch_year(make_client(no_network), 2020, raw)
            self.assertTrue(resumed.from_checkpoint)
            self.assertEqual(len(resumed.features), 3)
            self.assertEqual(no_network.calls, [])

    def test_interrupted_fetch_resumes_from_verified_checkpoint(self):
        with tempfile.TemporaryDirectory() as temporary:
            raw = Path(temporary) / "raw"
            first_session = FakeSession([
                FakeResponse(collection([make_feature(1)], matched=2)),
                requests.ConnectionError("interrupted"),
            ])
            with self.assertRaises(etl.EtlError):
                etl.fetch_year(make_client(first_session, page_size=1), 2020, raw)
            self.assertEqual(json.loads((raw / "checkpoint.json").read_text())["status"], "in_progress")

            second_session = FakeSession([
                FakeResponse(collection([make_feature(2)], matched=2)),
            ])
            result = etl.fetch_year(make_client(second_session, page_size=1), 2020, raw)
            self.assertEqual(len(result.features), 2)
            self.assertEqual([call["params"]["startIndex"] for call in second_session.calls], [1])

    def test_repeated_page_and_duplicate_objectid_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            raw = Path(temporary) / "raw"
            repeated = collection([make_feature(1)], matched=2)
            session = FakeSession([FakeResponse(repeated), FakeResponse(repeated)])
            with self.assertRaises(etl.PaginationError):
                etl.fetch_year(make_client(session, page_size=1), 2020, raw)

        with tempfile.TemporaryDirectory() as temporary:
            raw = Path(temporary) / "raw"
            session = FakeSession([
                FakeResponse(collection([make_feature(1)], matched=2)),
                FakeResponse(collection([make_feature(1)], matched=2)),
            ])
            with self.assertRaises(etl.PaginationError):
                etl.fetch_year(make_client(session, page_size=1), 2020, raw)

    def test_retries_are_bounded_and_client_errors_are_not_retried(self):
        sleeps = []
        session = FakeSession([
            FakeResponse(status=500),
            FakeResponse(collection([make_feature(1)], matched=1)),
        ])
        client = make_client(session, retries=1, sleep=sleeps.append)
        payload = client.fetch_page(2020, 0)
        self.assertEqual(len(payload["features"]), 1)
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(len(sleeps), 1)
        self.assertGreater(sleeps[0], 0)

        client_error = FakeSession([FakeResponse(status=400)])
        with self.assertRaises(etl.EtlError):
            make_client(client_error, retries=3).fetch_page(2020, 0)
        self.assertEqual(len(client_error.calls), 1)

        server_error = FakeSession([FakeResponse(status=500), FakeResponse(status=500), FakeResponse(status=500)])
        with self.assertRaises(etl.EtlError):
            make_client(server_error, retries=2).fetch_page(2020, 0)
        self.assertEqual(len(server_error.calls), 3)

    def test_year_filter_and_metadata_only_available_years(self):
        session = FakeSession([
            FakeResponse({"features": [{"attributes": {"FIRE_YEAR": 2021}}, {"attributes": {"FIRE_YEAR": 2020}}]})
        ])
        client = make_client(session)
        self.assertEqual(etl.fetch_available_years(client), [2020, 2021])
        self.assertEqual(session.calls[0]["url"], etl.ARCGIS_YEAR_QUERY_URL)
        self.assertEqual(client.base_query(2020)["CQL_FILTER"], "FIRE_YEAR = 2020")
        self.assertEqual(client.base_query(2020)["sortBy"], "OBJECTID")


class ProcessingTests(unittest.TestCase):
    def test_schema_mapping_area_length_and_web_crs(self):
        frame, validation = etl.features_to_geodataframe([make_feature()], 2020, 3005)
        self.assertEqual(frame.crs.to_epsg(), 3005)
        self.assertEqual(frame.iloc[0]["FIRE_NUMBER"], "C0001")
        self.assertEqual(frame.iloc[0]["VERSION_NUMBER"], 2020010101)
        self.assertAlmostEqual(frame.iloc[0]["calc_area_ha"], 100.0)
        self.assertAlmostEqual(frame.iloc[0]["calc_length_m"], 4000.0)
        self.assertEqual(validation["status"], "passed")
        original = frame.geometry.iloc[0].wkt
        web, web_validation = etl.geodataframe_to_web(frame, tolerance=0, precision=5)
        self.assertEqual(web.crs.to_epsg(), 4326)
        self.assertEqual(frame.geometry.iloc[0].wkt, original)
        self.assertEqual(web_validation["stored_epsg"], 4326)
        minx, miny, maxx, maxy = web.total_bounds
        self.assertTrue(-140 <= minx <= maxx <= -113)
        self.assertTrue(47 <= miny <= maxy <= 61)
        for x, y in web.geometry.iloc[0].exterior.coords:
            self.assertAlmostEqual(x, round(x, 5), places=9)
            self.assertAlmostEqual(y, round(y, 5), places=9)

    def test_declared_wgs84_is_transformed_without_axis_swap(self):
        geometry = {
            "type": "Polygon",
            "coordinates": [[
                [-122.0, 51.0], [-121.99, 51.0], [-121.99, 51.01], [-122.0, 51.01], [-122.0, 51.0]
            ]],
        }
        feature = make_feature(geometry=geometry)
        frame, _ = etl.features_to_geodataframe([feature], 2020, 4326)
        self.assertEqual(frame.crs.to_epsg(), 3005)
        self.assertGreater(frame.iloc[0]["calc_area_ha"], 0)
        web, _ = etl.geodataframe_to_web(frame, tolerance=0, precision=5)
        minx, miny, _, _ = web.total_bounds
        self.assertAlmostEqual(minx, -122.0, places=4)
        self.assertAlmostEqual(miny, 51.0, places=4)

        bad = make_feature(geometry={
            "type": "Polygon",
            "coordinates": [[[51.0, -122.0], [51.1, -122.0], [51.1, -121.9], [51.0, -122.0]]],
        })
        with self.assertRaises(etl.ValidationError):
            etl.features_to_geodataframe([bad], 2020, 3005)
        with self.assertRaises(etl.ValidationError):
            etl.parse_response_crs({"type": "FeatureCollection", "features": []})

    def test_invalid_empty_and_duplicate_records_are_explicitly_retained(self):
        bowtie = {
            "type": "Polygon",
            "coordinates": [[
                [1_000_000.0, 1_000_000.0],
                [1_001_000.0, 1_001_000.0],
                [1_000_000.0, 1_001_000.0],
                [1_001_000.0, 1_000_000.0],
                [1_000_000.0, 1_000_000.0],
            ]],
        }
        empty_feature = make_feature(4, number="C3", version=1)
        empty_feature["geometry"] = None
        features = [
            make_feature(1, number="C1", version=1),
            make_feature(2, number="C1", version=1),
            make_feature(3, number="C2", version=1, geometry=bowtie),
            empty_feature,
        ]
        frame, validation = etl.features_to_geodataframe(features, 2020, 3005)
        self.assertEqual(len(frame), 4)
        self.assertEqual(validation["empty_geometry_count"], 1)
        self.assertEqual(validation["invalid_geometry_count"], 1)
        self.assertEqual(validation["repaired_geometry_count"], 1)
        self.assertEqual(validation["duplicate_fire_number_rows"], 2)
        self.assertEqual(validation["duplicate_version_rows"], 2)
        self.assertTrue(frame.loc[frame["OBJECTID"] == 4, "geometry"].isna().all())
        self.assertEqual(set(frame.loc[frame["FIRE_NUMBER"] == "C1", "OBJECTID"]), {1, 2})

    def test_missing_or_mismatched_year_and_duplicate_objectid_fail(self):
        missing = make_feature()
        del missing["properties"]["FIRE_YEAR"]
        with self.assertRaises(etl.ValidationError):
            etl.features_to_geodataframe([missing], 2020, 3005)
        with self.assertRaises(etl.ValidationError):
            etl.features_to_geodataframe([make_feature(year=2021)], 2020, 3005)
        with self.assertRaises(etl.ValidationError):
            etl.features_to_geodataframe([make_feature(1), make_feature(1)], 2020, 3005)


class StorageTests(unittest.TestCase):
    def test_atomic_publication_manifest_and_incremental_plans(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            result = result_for([make_feature()], output / "raw" / "fire_year=2020" / "checkpoint.json")
            processed, web = etl.process_and_publish(result, output, 2020)
            self.assertEqual(processed["feature_count"], 1)
            self.assertEqual(web["stored_crs"], "EPSG:4326")
            for kind in ("processed", "web"):
                path = etl.partition_dir(output, kind, 2020)
                self.assertEqual(etl.inspect_partition(path)["status"], "valid")
                manifest = json.loads((path / "manifest.json").read_text())
                self.assertEqual(manifest["files"]["data.parquet"]["sha256"], etl.sha256_file(path / "data.parquet"))
            self.assertEqual(etl.plan_years([2020], output)[0].action, "skip")
            self.assertEqual(etl.plan_years([2020], output, stale_days=0)[0].action, "fetch")
            self.assertEqual(etl.plan_years([2020], output, force=True)[0].action, "fetch")

            web_path = etl.partition_dir(output, "web", 2020)
            for child in web_path.iterdir():
                child.unlink()
            web_path.rmdir()
            plan = etl.plan_years([2020], output)[0]
            self.assertEqual(plan.action, "web_only")
            raw_checkpoint = output / "raw" / "fire_year=2020" / "checkpoint.json"
            raw_checkpoint.unlink()
            rebuilt = etl.rebuild_web_from_processed(output, 2020, plan.processed_manifest)
            self.assertEqual(rebuilt["feature_count"], 1)

    def test_web_failure_leaves_analytical_partition_for_local_rebuild(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            result = result_for([make_feature()], output / "raw" / "fire_year=2020" / "checkpoint.json")
            with patch.object(etl, "geodataframe_to_web", side_effect=etl.ValidationError("web failed")):
                with self.assertRaises(etl.ValidationError):
                    etl.process_and_publish(result, output, 2020)
            self.assertEqual(
                etl.inspect_partition(etl.partition_dir(output, "processed", 2020))["status"],
                "valid",
            )
            self.assertEqual(
                etl.inspect_partition(etl.partition_dir(output, "web", 2020))["status"],
                "missing",
            )
            plan = etl.plan_years([2020], output)[0]
            self.assertEqual(plan.action, "web_only")
            rebuilt = etl.rebuild_web_from_processed(output, 2020, plan.processed_manifest)
            self.assertEqual(rebuilt["feature_count"], 1)

    def test_failed_publication_preserves_previous_partition(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "processed" / "fire_year=2020"
            frame, _ = etl.features_to_geodataframe([make_feature()], 2020, 3005)
            etl.publish_partition(frame, path, {"fire_year": 2020})
            old_data = (path / "data.parquet").read_bytes()
            old_manifest = (path / "manifest.json").read_bytes()
            with patch.object(etl.gpd.GeoDataFrame, "to_parquet", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    etl.publish_partition(frame, path, {"fire_year": 2020})
            self.assertEqual((path / "data.parquet").read_bytes(), old_data)
            self.assertEqual((path / "manifest.json").read_bytes(), old_manifest)
            self.assertFalse(list(path.parent.glob(".fire_year=2020.staging-*")))

    def test_empty_partition_has_manifest_and_valid_parquet(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            result = result_for([], output / "raw" / "fire_year=2020" / "checkpoint.json")
            processed, web = etl.process_and_publish(result, output, 2020)
            self.assertEqual(processed["feature_count"], 0)
            self.assertEqual(web["feature_count"], 0)
            self.assertEqual(etl.inspect_partition(etl.partition_dir(output, "processed", 2020))["status"], "valid")

    def test_checkpoint_checksum_corruption_is_not_silently_accepted(self):
        with tempfile.TemporaryDirectory() as temporary:
            raw = Path(temporary) / "raw"
            session = FakeSession([FakeResponse(collection([make_feature(1)], matched=1))])
            etl.fetch_year(make_client(session, page_size=1), 2020, raw)
            page = next((raw / "pages").glob("page_*.json"))
            page.write_text("{}", encoding="utf-8")
            with self.assertRaises(etl.CacheError):
                etl.fetch_year(make_client(FakeSession([]), page_size=1), 2020, raw)


class CacheLoaderTests(unittest.TestCase):
    def test_application_loads_only_complete_local_web_partitions(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            result = result_for([make_feature()], output / "raw" / "fire_year=2020" / "checkpoint.json")
            etl.process_and_publish(result, output, 2020)
            with patch.dict(os.environ, {"FIRE_HISTORY_YEARS": "2020"}):
                with patch.object(app_utils.requests, "get", side_effect=AssertionError("network used")):
                    frame = app_utils.load_fire_history(cache_root=output)
            self.assertEqual(len(frame), 1)
            self.assertEqual(frame.crs.to_epsg(), 4326)
            with patch.dict(os.environ, {"FIRE_HISTORY_YEARS": "2021"}):
                self.assertTrue(app_utils.load_fire_history(cache_root=output).empty)

    def test_missing_cache_is_empty_and_invalid_year_selection_is_clear(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.dict(os.environ, {"FIRE_HISTORY_YEARS": ""}):
                self.assertTrue(app_utils.load_fire_history(cache_root=Path(temporary)).empty)
            with patch.dict(os.environ, {"FIRE_HISTORY_YEARS": "not-a-year"}):
                with self.assertRaises(ValueError):
                    app_utils.load_fire_history(cache_root=Path(temporary))


class CliTests(unittest.TestCase):
    def test_dry_run_writes_nothing(self):
        class DryClient:
            def describe_schema(self):
                return {field: "xsd:string" for field in etl.REQUIRED_SOURCE_FIELDS}

            def fetch_page(self, year, offset, *, count=None):
                return collection([make_feature(1)], matched=1)

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "not-created"
            with patch.object(cli, "make_client", return_value=DryClient()):
                status = cli.main([
                    "fetch", "--year", "2020", "--dry-run", "--output-dir", str(output),
                    "--request-delay", "0", "--log-level", "ERROR",
                ])
            self.assertEqual(status, 0)
            self.assertFalse(output.exists())

    def test_invalid_year_range_is_a_nonzero_cli_failure(self):
        with self.assertRaises(SystemExit) as raised:
            cli.main(["fetch", "--start-year", "2022", "--end-year", "2020"])
        self.assertNotEqual(raised.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
