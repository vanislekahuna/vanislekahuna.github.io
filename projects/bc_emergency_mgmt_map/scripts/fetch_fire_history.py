#!/usr/bin/env python3
"""Command-line interface for the BC historical wildfire ETL."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Sequence

try:
    from scripts.fire_history_etl import (
        DEFAULT_BACKOFF_FACTOR,
        DEFAULT_COORDINATE_PRECISION,
        DEFAULT_MAX_BACKOFF,
        DEFAULT_PAGE_SIZE,
        DEFAULT_REQUEST_DELAY,
        DEFAULT_RETRIES,
        DEFAULT_SIMPLIFY_TOLERANCE,
        DEFAULT_TIMEOUT,
        EtlError,
        HttpClient,
        cached_partitions,
        ensure_output_directories,
        fetch_available_years,
        fetch_year,
        parse_page,
        plan_years,
        process_and_publish,
        rebuild_web_from_processed,
        validate_source_schema,
    )
except ModuleNotFoundError:
    from fire_history_etl import (
        DEFAULT_BACKOFF_FACTOR,
        DEFAULT_COORDINATE_PRECISION,
        DEFAULT_MAX_BACKOFF,
        DEFAULT_PAGE_SIZE,
        DEFAULT_REQUEST_DELAY,
        DEFAULT_RETRIES,
        DEFAULT_SIMPLIFY_TOLERANCE,
        DEFAULT_TIMEOUT,
        EtlError,
        HttpClient,
        cached_partitions,
        ensure_output_directories,
        fetch_available_years,
        fetch_year,
        parse_page,
        plan_years,
        process_and_publish,
        rebuild_web_from_processed,
        validate_source_schema,
    )

LOGGER = logging.getLogger(__name__)
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parents[1] / "data" / "fire_history"


def non_negative_int(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return parsed


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return parsed


def positive_float(value: str) -> float:
    parsed = float(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return parsed


def non_negative_float(value: str) -> float:
    parsed = float(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build resumable GeoParquet caches from BC historical wildfire perimeters."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    common.add_argument("--page-size", type=positive_int, default=DEFAULT_PAGE_SIZE)
    common.add_argument("--timeout", type=positive_float, default=DEFAULT_TIMEOUT)
    common.add_argument("--retries", type=non_negative_int, default=DEFAULT_RETRIES)
    common.add_argument("--backoff-factor", type=non_negative_float, default=DEFAULT_BACKOFF_FACTOR)
    common.add_argument("--max-backoff", type=positive_float, default=DEFAULT_MAX_BACKOFF)
    common.add_argument("--request-delay", type=non_negative_float, default=DEFAULT_REQUEST_DELAY)
    common.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR"))

    fetch = subparsers.add_parser("fetch", parents=[common], help="Fetch one year or an inclusive range")
    fetch.add_argument("--year", type=positive_int)
    fetch.add_argument("--start-year", type=positive_int)
    fetch.add_argument("--end-year", type=positive_int)
    fetch.add_argument("--dry-run", action="store_true", help="Read schema and a small sample; write nothing")
    fetch.add_argument("--sample-size", type=positive_int, default=2)
    fetch.add_argument("--force", action="store_true", help="Rebuild selected partitions and raw checkpoints")
    fetch.add_argument("--stale-days", type=non_negative_float, default=None)
    fetch.add_argument("--simplify-tolerance", type=non_negative_float, default=DEFAULT_SIMPLIFY_TOLERANCE)
    fetch.add_argument("--coordinate-precision", type=non_negative_int, default=DEFAULT_COORDINATE_PRECISION)

    list_parser = subparsers.add_parser("list", parents=[common], help="List remote years or local partitions")
    list_parser.add_argument("--available", action="store_true", help="List distinct years using metadata only")
    list_parser.add_argument("--cached", action="store_true", help="List processed and web partitions")
    return parser


def selected_years(args: argparse.Namespace, parser: argparse.ArgumentParser) -> list[int]:
    if args.year is not None:
        if args.start_year is not None or args.end_year is not None:
            parser.error("--year cannot be combined with --start-year or --end-year")
        return [args.year]
    if args.start_year is None or args.end_year is None:
        parser.error("fetch requires --year or both --start-year and --end-year")
    if args.start_year > args.end_year:
        parser.error("--start-year must not exceed --end-year")
    return list(range(args.start_year, args.end_year + 1))


def make_client(args: argparse.Namespace) -> HttpClient:
    return HttpClient(
        page_size=args.page_size,
        timeout=args.timeout,
        retries=args.retries,
        backoff_factor=args.backoff_factor,
        max_backoff=args.max_backoff,
        request_delay=args.request_delay,
    )


def run_dry_run(client: HttpClient, years: Sequence[int], sample_size: int) -> None:
    schema = client.describe_schema()
    validate_source_schema(schema)
    print("WFS schema fields: " + ", ".join(sorted(schema)))
    for year in years:
        payload = client.fetch_page(year, 0, count=sample_size)
        page = parse_page(payload, year)
        print(
            f"Dry run year={year} matched={page['expected_total']} "
            f"sampled={len(page['features'])} crs=EPSG:{page['source_epsg']} "
            f"crs_name={page['source_crs_name']}"
        )
        for feature in page["features"]:
            properties = feature.get("properties", {})
            print(
                f"  OBJECTID={properties.get('OBJECTID')} "
                f"FIRE_NUMBER={properties.get('FIRE_NUMBER')} "
                f"VERSION_NUMBER={properties.get('VERSION_NUMBER')}"
            )
    print("Dry run complete; no files were written.")


def run_fetch(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    years = selected_years(args, parser)
    if args.coordinate_precision > 10:
        parser.error("--coordinate-precision must be between 0 and 10")
    client = make_client(args)
    if args.dry_run:
        run_dry_run(client, years, min(args.sample_size, args.page_size))
        return 0

    schema = client.describe_schema()
    validate_source_schema(schema)
    ensure_output_directories(args.output_dir)
    plans = plan_years(
        years,
        args.output_dir,
        stale_days=args.stale_days,
        force=args.force,
    )
    for plan in plans:
        if plan.action == "skip":
            LOGGER.info("Skipping %d: %s", plan.year, plan.reason)
            continue
        if plan.action == "web_only":
            LOGGER.info("Rebuilding local web partition for %d: %s", plan.year, plan.reason)
            manifest = rebuild_web_from_processed(
                args.output_dir,
                plan.year,
                plan.processed_manifest,
                simplify_tolerance=args.simplify_tolerance,
                coordinate_precision=args.coordinate_precision,
            )
            print(f"Web partition year={plan.year} features={manifest['feature_count']} status=complete")
            continue
        LOGGER.info("Fetching %d: %s", plan.year, plan.reason)
        result = fetch_year(
            client,
            plan.year,
            args.output_dir / "raw" / f"fire_year={plan.year}",
            force=plan.restart_raw,
        )
        processed, web = process_and_publish(
            result,
            args.output_dir,
            plan.year,
            simplify_tolerance=args.simplify_tolerance,
            coordinate_precision=args.coordinate_precision,
        )
        processed_path = args.output_dir / "processed" / f"fire_year={plan.year}" / "data.parquet"
        web_path = args.output_dir / "web" / f"fire_year={plan.year}" / "data.parquet"
        print(
            f"Published year={plan.year} features={processed['feature_count']} "
            f"processed_bytes={processed_path.stat().st_size} web_bytes={web_path.stat().st_size} "
            f"validation={processed['validation']['status']}"
        )
    return 0


def run_list(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if not args.available and not args.cached:
        parser.error("list requires --available or --cached")
    client = make_client(args)
    if args.available:
        years = fetch_available_years(client)
        print("Available fire years: " + ", ".join(str(year) for year in years))
    if args.cached:
        for kind in ("processed", "web"):
            partitions = cached_partitions(args.output_dir, kind)
            if not partitions:
                print(f"No {kind} partitions found under {args.output_dir / kind}")
            for partition in partitions:
                manifest = partition.get("manifest", {})
                print(
                    f"{kind} year={partition['fire_year']} status={partition['status']} "
                    f"features={manifest.get('feature_count', 'unknown')} "
                    f"retrieved={manifest.get('retrieval_timestamp', 'unknown')} "
                    f"path={partition['path']}"
                )
                if partition.get("error"):
                    print(f"  error={partition['error']}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    try:
        if args.command == "fetch":
            return run_fetch(args, parser)
        if args.command == "list":
            return run_list(args, parser)
        parser.error(f"Unknown command {args.command}")
    except (EtlError, OSError, ValueError) as exc:
        LOGGER.error("ETL failed: %s", exc)
        return 1
    except KeyboardInterrupt:
        LOGGER.error("ETL interrupted")
        return 130
    return 2


if __name__ == "__main__":
    sys.exit(main())
