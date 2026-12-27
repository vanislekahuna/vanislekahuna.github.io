import logging
import json
import requests
import os
import sys
from pathlib import Path
import numpy as np
import pandas as pd
import geopandas as gpd

from shapely.geometry import shape, Point, Polygon
from math import radians, cos, sin, asin, sqrt
from rate_limiter import get_rate_limiter
from geocode_cache import get_cache

# Force immediate output to stderr (works better on Render)
logging.basicConfig(
    level=logging.INFO,
    format='[%(levelname)s] %(message)s',
    stream=sys.stderr  # Send to stderr instead of stdout
)
logger = logging.getLogger(__name__)

def bc_alerts_api():
    """Retrieves the data from fake the B.C. Emergency Orders and Alerts API"""

    alerts_api = "https://services6.arcgis.com/ubm4tcTYICKBpist/ArcGIS/rest/services/Evacuation_Orders_and_Alerts/FeatureServer/0/query?where=1%3D1&objectIds=&time=&geometry=&geometryType=esriGeometryEnvelope&inSR=&spatialRel=esriSpatialRelIntersects&resultType=none&distance=0.0&units=esriSRUnit_Meter&returnGeodetic=false&outFields=*&returnGeometry=true&returnCentroid=false&featureEncoding=esriDefault&multipatchOption=xyFootprint&maxAllowableOffset=&geometryPrecision=&outSR=&datumTransformation=&applyVCSProjection=false&returnIdsOnly=false&returnUniqueIdsOnly=false&returnCountOnly=false&returnExtentOnly=false&returnQueryGeometry=false&returnDistinctValues=false&cacheHint=false&orderByFields=&groupByFieldsForStatistics=&outStatistics=&having=&resultOffset=&resultRecordCount=0&returnZ=false&returnM=false&returnExceededLimitFeatures=true&quantizationParameters=&sqlFormat=none&f=pgeojson&token="

    try:
        print("Now calling the B.C. Emergency Orders and Alerts API...")

        # Call the API
        response = requests.get(alerts_api)
        print(f"API response code: {response.status_code}")

        if response.status_code != 200:
            print(f"ERROR: API returned status code {response.status_code}")
            return gpd.GeoDataFrame()

        # Parse JSON response
        js = response.json()

        # Check if we have features
        if 'features' not in js or len(js['features']) == 0:
            print("WARNING: GeoDataFrame is empty - no emergency events found")
            return gpd.GeoDataFrame()

        print(f"Successfully retrieved {len(js['features'])} emergency events\n")

        # Extract data from features
        event_data = []
        for feature in js["features"]:
            props = feature["properties"]

            # Get geometry
            geom = shape(feature["geometry"])

            if geom.geom_type == "MultiPolygon":
                print(f"Event: {props.get('EVENT_NAME', 'Unknown')} | ID: {feature.get('id', 'N/A')} | Type: {geom.geom_type}")

                for geom_part in geom.geoms:
                  event_data.append({
                    'event_id': feature.get('id'),
                    'event_name': props.get('EVENT_NAME'),
                    'event_type': props.get('EVENT_TYPE'),
                    'order_alert_status': props.get('ORDER_ALERT_STATUS'),
                    'issuing_agency': props.get('ISSUING_AGENCY'),
                    'preoc_code': props.get('PREOC_CODE'),
                    'order_alert_name': props.get('ORDER_ALERT_NAME'),
                    'event_number': props.get('EVENT_NUMBER'),
                    'date_modified': props.get('DATE_MODIFIED'),
                    'feature_area_sqm': props.get('FEATURE_AREA_SQM'),
                    'feature_length_m': props.get('FEATURE_LENGTH_M'),
                    'geometry': geom_part  # Corrected from 'geometry': geom
                  })

            # Check if this is a Polygon with multiple rings (coordinate arrays)
            elif geom.geom_type == 'Polygon' and len(geom.exterior.coords) > 0:
                # Get all coordinate rings from the geometry
                coords = feature["geometry"]["coordinates"]
                num_parts = len(coords)

                print(f"Event: {props.get('EVENT_NAME', 'Unknown')} | ID: {feature.get('id', 'N/A')} | Parts: {num_parts}")

                # Create a separate entry for each coordinate ring
                for part_num, ring_coords in enumerate(coords, start=1):
                    polygon_geom = Polygon(ring_coords)

                    event_data.append({
                        'event_id': feature.get('id'),
                        'event_name': props.get('EVENT_NAME'),
                        'event_type': props.get('EVENT_TYPE'),
                        'order_alert_status': props.get('ORDER_ALERT_STATUS'),
                        'issuing_agency': props.get('ISSUING_AGENCY'),
                        'preoc_code': props.get('PREOC_CODE'),
                        'order_alert_name': props.get('ORDER_ALERT_NAME'),
                        'event_number': props.get('EVENT_NUMBER'),
                        'date_modified': props.get('DATE_MODIFIED'),
                        'feature_area_sqm': props.get('FEATURE_AREA_SQM'),
                        'feature_length_m': props.get('FEATURE_LENGTH_M'),
                        'geometry': polygon_geom,
                        'part_num': part_num,
                        'total_parts': num_parts
                    })

            else:
                # Single polygon or other geometry type
                print(f"Event: {props.get('EVENT_NAME', 'Unknown')} | ID: {feature.get('id', 'N/A')} | Type: {geom.geom_type}")

                event_data.append({
                    'event_id': feature.get('id'),
                    'event_name': props.get('EVENT_NAME'),
                    'event_type': props.get('EVENT_TYPE'),
                    'order_alert_status': props.get('ORDER_ALERT_STATUS'),
                    'issuing_agency': props.get('ISSUING_AGENCY'),
                    'preoc_code': props.get('PREOC_CODE'),
                    'order_alert_name': props.get('ORDER_ALERT_NAME'),
                    'event_number': props.get('EVENT_NUMBER'),
                    'date_modified': props.get('DATE_MODIFIED'),
                    'feature_area_sqm': props.get('FEATURE_AREA_SQM'),
                    'feature_length_m': props.get('FEATURE_LENGTH_M'),
                    'geometry': geom,
                    'part_num': 1,
                    'total_parts': 1
                })


        # Create GeoDataFrame
        gdf = gpd.GeoDataFrame(event_data, crs='EPSG:4326')

        print(f"\nSuccessfully created GeoDataFrame with {len(gdf)} emergency events")
        return gdf

    except requests.exceptions.RequestException as e:
        print(f"ERROR: Failed to fetch data from API - {str(e)}")
        return gpd.GeoDataFrame()

    except Exception as e:
        print(f"ERROR: An unexpected error occurred - {str(e)}")
        return gpd.GeoDataFrame()


WILDFIRE_API_URL = "https://services6.arcgis.com/ubm4tcTYICKBpist/arcgis/rest/services/BCWS_FirePerimeters_PublicView/FeatureServer/0/query"
WILDFIRE_LOCATION_API_URL = "https://services6.arcgis.com/ubm4tcTYICKBpist/arcgis/rest/services/BCWS_ActiveFires_PublicView/FeatureServer/0/query"
WILDFIRE_PAGE_SIZE = 1000
WILDFIRE_LOCATION_FIELDS = (
    "FIRE_YEAR",
    "FIRE_NUMBER",
    "GEOGRAPHIC_DESCRIPTION",
)
WILDFIRE_ATTRIBUTE_FIELDS = (
    "OBJECTID",
    "FIRE_YEAR",
    "FIRE_NUMBER",
    "FIRE_SIZE_HECTARES",
    "FIRE_STATUS",
    "SOURCE",
    "TRACK_DATE",
    "LOAD_DATE",
    "FIRE_URL",
)
WILDFIRE_EVENT_FIELDS = (
    "event_id",
    "event_name",
    "event_type",
    "order_alert_status",
)


def _empty_wildfire_geodf():
    empty = gpd.GeoDataFrame(
        {"geometry": []}, geometry="geometry", crs="EPSG:4326"
    )
    for column in WILDFIRE_ATTRIBUTE_FIELDS + WILDFIRE_EVENT_FIELDS + ("GEOGRAPHIC_DESCRIPTION",):
        empty[column] = pd.Series(dtype="object")
    return empty


def filter_active_wildfires(wildfire_geodf):
    """Return only wildfire perimeters whose FIRE_STATUS is not Out."""
    if wildfire_geodf is None:
        return _empty_wildfire_geodf()
    if wildfire_geodf.empty or "FIRE_STATUS" not in wildfire_geodf.columns:
        return wildfire_geodf
    statuses = (
        wildfire_geodf["FIRE_STATUS"]
        .fillna("")
        .astype(str)
        .str.strip()
        .str.lower()
    )
    return wildfire_geodf.loc[statuses != "out"].copy()


def wildfire_location_text(record):
    """Return a plain-text incident location or N/A when unavailable."""
    value = record.get("GEOGRAPHIC_DESCRIPTION")
    if value is None:
        return "N/A"
    try:
        if pd.isna(value):
            return "N/A"
    except (TypeError, ValueError):
        pass
    return str(value).strip() or "N/A"


def _wildfire_location_key(record):
    year = record.get("FIRE_YEAR")
    number = record.get("FIRE_NUMBER")
    return (
        "" if year is None else str(year),
        "" if number is None else str(number).strip().upper(),
    )


def bc_wildfire_locations_api():
    """Retrieve optional incident locations keyed by fire year and number."""
    params = {
        "where": "1=1",
        "outFields": ",".join(WILDFIRE_LOCATION_FIELDS),
        "returnGeometry": "false",
        "f": "json",
        "orderByFields": "OBJECTID",
        "resultRecordCount": WILDFIRE_PAGE_SIZE,
    }
    locations = {}
    offset = 0
    previous_page = None

    try:
        while True:
            params["resultOffset"] = offset
            response = requests.get(
                WILDFIRE_LOCATION_API_URL,
                params=params,
                timeout=(10, 60),
            )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("Wildfire location API returned an invalid response")
            if payload.get("error"):
                raise ValueError(f"Wildfire location API error: {payload['error']}")
            page = payload.get("features")
            if not isinstance(page, list):
                raise ValueError("Wildfire location API response does not contain features")
            if not page:
                break

            page_marker = json.dumps(page, sort_keys=True)
            if page_marker == previous_page:
                raise ValueError("Wildfire location API pagination repeated a page")
            previous_page = page_marker
            for feature in page:
                attributes = feature.get("attributes") or {}
                key = _wildfire_location_key(attributes)
                if key not in locations or not locations[key]:
                    locations[key] = attributes.get("GEOGRAPHIC_DESCRIPTION")
            offset += len(page)
            if (
                len(page) < WILDFIRE_PAGE_SIZE
                and not payload.get("exceededTransferLimit", False)
            ):
                break
    except requests.exceptions.RequestException as exc:
        logger.warning("Could not load wildfire incident locations; using N/A: %s", exc)
    except Exception as exc:
        logger.warning("Unexpected error loading wildfire incident locations; using N/A: %s", exc)

    return locations


def bc_wildfires_api():
    """Retrieve current wildfire perimeters whose FIRE_STATUS is not Out."""
    params = {
        "where": "FIRE_STATUS <> 'Out'",
        "outFields": ",".join(WILDFIRE_ATTRIBUTE_FIELDS),
        "returnGeometry": "true",
        "outSR": "4326",
        "f": "pgeojson",
        "orderByFields": "OBJECTID",
        "resultRecordCount": WILDFIRE_PAGE_SIZE,
    }
    features = []
    offset = 0
    previous_page = None

    try:
        while True:
            params["resultOffset"] = offset
            response = requests.get(
                WILDFIRE_API_URL,
                params=params,
                timeout=(10, 60),
            )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("Wildfire API returned an invalid response")
            if payload.get("error"):
                raise ValueError(f"Wildfire API error: {payload['error']}")
            page = payload.get("features")
            if not isinstance(page, list):
                raise ValueError("Wildfire API response does not contain a features array")
            if not page:
                break

            page_marker = json.dumps(page, sort_keys=True)
            if page_marker == previous_page:
                raise ValueError("Wildfire API pagination repeated a page")
            previous_page = page_marker
            features.extend(page)
            offset += len(page)
            if (
                len(page) < WILDFIRE_PAGE_SIZE
                and not payload.get("exceededTransferLimit", False)
            ):
                break

        records = []
        for feature in features:
            props = feature.get("properties") or {}
            status = props.get("FIRE_STATUS")
            if str(status).strip().lower() == "out":
                continue
            try:
                geometry = shape(feature["geometry"])
            except Exception as exc:
                logger.warning("Skipping wildfire feature with invalid geometry: %s", exc)
                continue
            if geometry.geom_type not in {"Polygon", "MultiPolygon"} or geometry.is_empty:
                logger.warning("Skipping non-polygon or empty wildfire geometry")
                continue

            record = dict(props)
            record.update({
                "event_id": props.get("OBJECTID", props.get("FIRE_NUMBER")),
                "event_name": props.get("FIRE_NUMBER") or "Unknown wildfire",
                "event_type": "Wildfire",
                "order_alert_status": status,
                "geometry": geometry,
            })
            records.append(record)

        if not records:
            print("No current wildfire perimeters with FIRE_STATUS other than Out")
            return _empty_wildfire_geodf()

        locations = bc_wildfire_locations_api()
        for record in records:
            record["GEOGRAPHIC_DESCRIPTION"] = locations.get(
                _wildfire_location_key(record)
            )

        wildfire_gdf = gpd.GeoDataFrame(
            records, geometry="geometry", crs="EPSG:4326"
        )
        print(f"Successfully retrieved {len(wildfire_gdf)} current wildfire perimeters")
        for record in records:
            print(
                f"Wildfire: {wildfire_location_text(record)} | "
                f"Fire Number: {record.get('FIRE_NUMBER') or 'N/A'} | "
                f"Status: {record.get('FIRE_STATUS') or 'N/A'}"
            )
        return wildfire_gdf
    except requests.exceptions.RequestException as exc:
        logger.error("Failed to fetch current wildfire perimeters: %s", exc)
    except Exception as exc:
        logger.error("Unexpected error while fetching current wildfire perimeters: %s", exc)

    return _empty_wildfire_geodf()


def _selected_fire_history_years():
    value = os.environ.get("FIRE_HISTORY_YEARS", "").strip()
    if not value:
        return None
    years = set()
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            year = int(part)
        except ValueError as exc:
            raise ValueError(
                "FIRE_HISTORY_YEARS must be a comma-separated list of years"
            ) from exc
        if year < 1 or year > 9999:
            raise ValueError(f"Invalid FIRE_HISTORY_YEARS value: {year}")
        years.add(year)
    return years


def load_fire_history(cache_root=None):
    """Load complete local web partitions without contacting external services."""
    root = Path(cache_root) if cache_root is not None else Path(__file__).resolve().parents[1] / "data" / "fire_history"
    web_root = root / "web"
    empty = gpd.GeoDataFrame(
        {
            "FIRE_YEAR": pd.Series(dtype="int64"),
            "FIRE_NUMBER": pd.Series(dtype="object"),
            "geometry": [],
        },
        geometry="geometry",
        crs="EPSG:4326",
    )
    selected_years = _selected_fire_history_years()
    if not web_root.exists():
        logger.info("Historical wildfire web cache missing at %s; continuing without it", web_root)
        return empty

    frames = []
    for manifest_path in sorted(web_root.glob("fire_year=*/manifest.json")):
        partition = manifest_path.parent
        try:
            year = int(partition.name.split("=", 1)[1])
            if selected_years is not None and year not in selected_years:
                continue
            with manifest_path.open(encoding="utf-8") as source_file:
                manifest = json.load(source_file)
            if manifest.get("status") != "complete" or manifest.get("schema_version") != "1.0":
                raise ValueError("partition manifest is not complete or uses an unsupported schema")
            if manifest.get("stored_crs") != "EPSG:4326":
                raise ValueError("web partition manifest does not declare EPSG:4326")
            frame = gpd.read_parquet(partition / "data.parquet")
            if frame.crs is None or frame.crs.to_epsg() != 4326:
                raise ValueError("web partition does not contain declared EPSG:4326 geometry")
            frame = frame.to_crs("EPSG:4326")
            if "FIRE_YEAR" in frame.columns and not frame.empty:
                if any(int(value) != year for value in frame["FIRE_YEAR"]):
                    raise ValueError("partition year does not match its contents")
            frames.append(frame)
        except Exception as exc:
            logger.error("Could not load historical wildfire partition %s: %s", partition, exc)
    if not frames:
        return empty
    return gpd.GeoDataFrame(
        pd.concat(frames, ignore_index=True),
        geometry="geometry",
        crs="EPSG:4326",
    )


def load_transmission_lines():
    """Load cached transmission lines, or return an empty layer if unavailable."""
    path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "data", "transmission_lines.geojson")
    )
    empty_lines = gpd.GeoDataFrame(
        {"geometry": []}, geometry="geometry", crs="EPSG:4326"
    )

    if not os.path.exists(path):
        logger.warning(
            "Transmission-line cache missing at %s; continuing without transmission lines",
            path,
        )
        return empty_lines

    try:
        with open(path, encoding="utf-8") as source_file:
            geojson = json.load(source_file)
        if (
            not isinstance(geojson, dict)
            or geojson.get("type") != "FeatureCollection"
            or not isinstance(geojson.get("features"), list)
        ):
            raise ValueError("Expected a GeoJSON FeatureCollection")
        lines_gdf = gpd.GeoDataFrame.from_features(
            geojson["features"], crs="EPSG:4326"
        )
        if "geometry" not in lines_gdf.columns:
            return empty_lines
        if lines_gdf.crs is None:
            lines_gdf = lines_gdf.set_crs("EPSG:4326")
        else:
            lines_gdf = lines_gdf.to_crs("EPSG:4326")
        return lines_gdf
    except Exception as exc:
        logger.error("Could not load transmission-line cache %s: %s", path, exc)
        return empty_lines


def _flag_lines_in_polygons(lines_gdf, poly_geodf, flag_column):
    """Flag lines intersecting polygons without modifying the polygons."""
    lines = lines_gdf.copy()
    if lines.empty:
        lines[flag_column] = pd.Series(index=lines.index, dtype=bool)
        return lines

    if poly_geodf is None or poly_geodf.empty or "geometry" not in poly_geodf.columns:
        lines[flag_column] = False
        return lines

    original_index = lines.index
    lines = lines.reset_index(drop=True)
    try:
        target_crs = poly_geodf.crs if poly_geodf.crs is not None else lines.crs
        if target_crs is None:
            target_crs = "EPSG:4326"

        lines_for_join = lines
        if lines_for_join.crs is None:
            lines_for_join = lines_for_join.set_crs(target_crs)
        elif lines_for_join.crs != target_crs:
            lines_for_join = lines_for_join.to_crs(target_crs)

        join_lines = lines_for_join[["geometry"]].copy().reset_index(drop=True)
        join_lines["_line_position"] = np.arange(len(join_lines))
        polygons = poly_geodf[["geometry"]].copy().reset_index(drop=True)
        joined = gpd.sjoin(
            join_lines,
            polygons,
            how="left",
            predicate="intersects",
        )
        matched_positions = joined.loc[
            joined["index_right"].notna(), "_line_position"
        ].unique()
        flags = np.zeros(len(lines), dtype=bool)
        flags[matched_positions.astype(int)] = True
        lines[flag_column] = flags
    except Exception as exc:
        logger.error(
            "Could not compare transmission lines for %s: %s", flag_column, exc
        )
        lines[flag_column] = False

    lines.index = original_index
    return lines


def flag_lines_in_evacuations(lines_gdf, poly_geodf):
    """Flag lines intersecting evacuation polygons."""
    return _flag_lines_in_polygons(lines_gdf, poly_geodf, "in_evacuation")


def flag_lines_in_wildfires(lines_gdf, wildfire_geodf):
    """Flag lines intersecting current wildfire perimeters."""
    return _flag_lines_in_polygons(
        lines_gdf, filter_active_wildfires(wildfire_geodf), "in_wildfire"
    )


def flag_lines_in_emergencies(lines_gdf, poly_geodf, wildfire_geodf=None):
    """Combine evacuation and wildfire intersections into one affected flag."""
    lines = flag_lines_in_evacuations(lines_gdf, poly_geodf)
    lines = flag_lines_in_wildfires(lines, wildfire_geodf)
    lines["in_affected"] = (
        lines["in_evacuation"].fillna(False).astype(bool)
        | lines["in_wildfire"].fillna(False).astype(bool)
    )
    return lines


def retrieve_site_data():
    """Retrieve the geocoordinates of our sites assets"""

    # synth_link = "https://raw.githubusercontent.com/vanislekahuna/bc-cc-maps/refs/heads/main/data/synth_data.csv"
    synth_link = "https://raw.githubusercontent.com/vanislekahuna/bc-cc-maps/refs/heads/main/data/combined_facilities.csv"
    col_renames = {
        "facility_name": "site_name",
        "latitude": "lat",
        "longitude": "lon",
        "total_spaces": "max_capacity"
    }
    sites = pd.read_csv(synth_link)
    sites = sites.rename(columns=col_renames)

    # Convert lat/lon to float, replacing invalid values with NaN
    sites['lat'] = pd.to_numeric(sites['lat'], errors='coerce')
    sites['lon'] = pd.to_numeric(sites['lon'], errors='coerce')

    # Count rows with invalid coordinates before dropping
    invalid_coords = sites[sites['lat'].isna() | sites['lon'].isna()]
    if len(invalid_coords) > 0:
        print(f"WARNING: Dropped {len(invalid_coords)} sites with invalid coordinates")

    # Drop rows with invalid coordinates
    sites = sites.dropna(subset=['lat', 'lon'])

    print(f"Successfully loaded {len(sites)} sites with valid coordinates")

    return sites


def check_sites_in_emergencies(sites_df, poly_geodf, wildfire_geodf=None):
    """Check which sites fall within evacuation or wildfire polygons."""
    sites_gdf = gpd.GeoDataFrame(
        sites_df,
        geometry=gpd.points_from_xy(sites_df.lon, sites_df.lat),
        crs='EPSG:4326'
    )

    polygon_frames = []
    for polygons in (poly_geodf, filter_active_wildfires(wildfire_geodf)):
        if polygons is None or polygons.empty:
            continue
        frame = polygons[['event_name', 'event_type', 'geometry']].copy()
        if frame.crs is None:
            frame = frame.set_crs(sites_gdf.crs)
        elif frame.crs != sites_gdf.crs:
            frame = frame.to_crs(sites_gdf.crs)
        polygon_frames.append(frame)

    if not polygon_frames:
        sites_with_events = sites_df.copy()
        sites_with_events['event_name'] = np.nan
        sites_with_events['event_type'] = np.nan
        return sites_with_events

    emergency_polygons = gpd.GeoDataFrame(
        pd.concat(polygon_frames, ignore_index=True),
        geometry='geometry',
        crs=sites_gdf.crs
    )
    sites_in_emergency = gpd.sjoin(
        sites_gdf,
        emergency_polygons,
        how='left',
        predicate='within'
    )

    sites_in_emergency = sites_in_emergency.drop(columns=['geometry', 'index_right'], errors='ignore')

    return sites_in_emergency



def haversine_distance(lat1, lon1, lat2, lon2):
    """Calculate distance between two points in km"""
    # Convert to radians
    lat1, lon1, lat2, lon2 = map(radians, [lat1, lon1, lat2, lon2])
    
    # Haversine formula
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = sin(dlat/2)**2 + cos(lat1) * cos(lat2) * sin(dlon/2)**2
    c = 2 * asin(sqrt(a))
    km = 6371 * c  # Radius of Earth in km
    
    return km


def generate_search_suggestion(failed_address):
    """Generate helpful search suggestion based on failed input"""
    
    # Check what user entered
    has_numbers = any(char.isdigit() for char in failed_address)
    has_comma = ',' in failed_address
    is_short = len(failed_address.strip()) < 5
    
    # Generate context-aware suggestion
    if is_short:
        return '❌ Address too short. Try: "Vancouver, BC" or "123 Main St, Victoria"'
    
    elif not has_numbers and not has_comma:
        # Likely just a street name or city
        return f'❌ No results found. Try: "{failed_address}, Vancouver, BC"'
    
    elif has_numbers and not has_comma:
        # Has street number but no city
        return f'❌ No results found. Try: "{failed_address}, BC"'
    
    elif has_comma:
        # Well-formatted but still failed - might be typo or non-existent
        suggestions = [
            '"123 Main St, Vancouver, BC"',
            '"Victoria, BC"',
            '"V6B 1A1"'  # Postal code example
        ]
        import random
        suggestion = random.choice(suggestions)
        return f'❌ Address not found. Try being more specific like: {suggestion}'
    
    else:
        # Generic fallback
        return '❌ No results found. Try: "City, BC" or "123 Street Name, City, BC"'
    

# def geocode_address(address):
#     """Geocode address using OpenStreetMap Nominatim"""
#     try:
#         url = "https://nominatim.openstreetmap.org/search"
#         params = {
#             'q': address,
#             'format': 'json',
#             'limit': 1,
#             'countrycodes': 'ca' # Adding this to try to restricts to Canada, speeds up search
#         }
#         headers = {
#             'User-Agent': 'BC-Emergency-Dashboard/1.0'
#         }

#         logger.info(f"[GEOCODE] Sending request to {url}")
        
#         response = requests.get(url, params=params, headers=headers, timeout=5)

#         logger.info(f"[GEOCODE] Response status: {response.status_code}")
#         logger.info(f"[GEOCODE] Response time: {response.elapsed.total_seconds()}s")
        
#         if response.status_code == 200:
#             results = response.json()
#             logger.info(f"[GEOCODE] Found {len(results)} results")
#             if results:
#                 latitude = float(results[0]['lat'])
#                 longitude = float(results[0]['lon'])
#                 return latitude, longitude 

#         logger.info(f"[GEOCODE] No results found for address")
#         return None, None
    
    # except Exception as e:
    #     logger.info(f"Geocoding error: {e}")
    #     return None, None


def geocode_address(address):
    """
    Geocode address using Google Maps with rate limiting and caching
    
    Safety features:
    - Caches results for 30 days (no duplicate API calls)
    - Rate limited to 10 req/sec, 500 req/day
    - Monthly budget cap of $50 (well under $200 free tier)
    - Detailed logging and cost tracking
    """
    
    # Check cache first
    cache = get_cache()
    cached_lat, cached_lon = cache.get(address)
    if cached_lat and cached_lon:
        return cached_lat, cached_lon
    
    # Get API key
    api_key = os.environ.get('geocoder_key')
    
    if not api_key:
        logger.error("[GEOCODE] geocoder_key not set in environment")
        return None, None
    
    # Check rate limiter
    limiter = get_rate_limiter()
    
    if not limiter.can_make_request():
        stats = limiter.get_stats()
        logger.error(f"[GEOCODE] RATE LIMIT EXCEEDED - Daily: {stats['daily_requests']}/{limiter.requests_per_day}, Cost: ${stats['monthly_cost']:.2f}")
        return None, None
    
    try:
        logger.info(f"[GEOCODE] API REQUEST for: {address}")
        
        url = "https://maps.googleapis.com/maps/api/geocode/json"
        params = {
            'address': address,
            'key': api_key,
            'region': 'ca'
        }
        
        response = requests.get(url, params=params, timeout=5)
        
        # Record request (for rate limiting)
        limiter.record_request()
        
        # Log stats
        stats = limiter.get_stats()
        logger.info(f"[GEOCODE] Status: {response.status_code} | Daily: {stats['daily_requests']} | Cost: ${stats['monthly_cost']:.2f}")
        
        if response.status_code == 200:
            data = response.json()
            
            if data['status'] == 'OK' and data['results']:
                location = data['results'][0]['geometry']['location']
                lat = location['lat']
                lon = location['lng']
                
                # Cache the result
                cache.set(address, lat, lon)
                
                logger.info(f"[GEOCODE] SUCCESS - Lat: {lat}, Lon: {lon}")
                return lat, lon
            
            elif data['status'] == 'OVER_QUERY_LIMIT':
                logger.error("[GEOCODE] OVER_QUERY_LIMIT - Google API quota exceeded!")
                return None, None
            
            else:
                logger.warning(f"[GEOCODE] No results: {data['status']}")
        
        else:
            logger.error(f"[GEOCODE] HTTP {response.status_code}: {response.text[:200]}")
        
        return None, None
    
    except requests.Timeout:
        logger.error("[GEOCODE] TIMEOUT after 5 seconds")
        return None, None
    
    except Exception as e:
        logger.error(f"[GEOCODE] ERROR: {type(e).__name__} - {str(e)}")
        import traceback
        logger.error(traceback.format_exc())
        return None, None