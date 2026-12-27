
# BC Emergency Management Dashboard

A real-time interactive dashboard for monitoring emergency events and evacuation sites across British Columbia. Built with Python Dash, this tool helps emergency managers and the public visualize active emergency orders/alerts and identify affected evacuation sites.

![Dashboard Status](https://img.shields.io/badge/status-active-success)
![Python](https://img.shields.io/badge/python-3.11-blue)
![License](https://img.shields.io/badge/license-MIT-green)


View the product at: [vanislekahuna-github-io.onrender.com](https://vanislekahuna-github-io.onrender.com/)

## Features

- **Real-Time Emergency Data**: Fetches live evacuation orders and alerts from BC Emergency Management
- **Interactive Map**: OpenStreetMap-based visualization with zoom, pan, and hover interactions
- **Smart Filtering**: Filter sites by city, event type, event name, or affected status
- **Dynamic Metrics**: Real-time cards showing total sites and capacity
- **Spatial Analysis**: Point-in-polygon detection to identify sites within emergency boundaries
- **Current Wildfire Perimeters**: Live non-Out wildfire polygons with red outlines and status-based fills
- **Transmission Lines**: Cached BC electrical transmission lines with evacuation/wildfire affected-area highlighting
- **Responsive Design**: Dark mode interface optimized for desktop and mobile
- **Auto-Zoom**: Map automatically centers on filtered results


## Tech Stack

- **Backend**: Python 3.11, Dash 3.3.0
- **Geospatial**: GeoPandas, Shapely
- **Visualization**: Plotly, Dash DataTable
- **Data Sources**: 
  - BC Emergency Management API (real-time)
  - BC Wildfire Service ArcGIS FeatureServer (real-time)
  - GitHub-hosted site data (CSV)
  - BC Data Catalogue transmission lines (locally cached GeoJSON)
- **Deployment**: Render (eu-central-1)


## Quick Start

### Prerequisites
- Python 3.11+
- pip
- Git Bash

### Installation

```bash
# Clone the repository
git clone https://github.com/vanislekahuna/vanislekahuna.github.io.git
cd vanislekahuna.github.io/projects/bc_emergency_mgmt_map

# Install dependencies
pip install -r requirements.txt

# Run the app
python src/app.py
```

Open your browser to `http://localhost:8050`


## Project Structure

```
bc_emergency_mgmt_map/
│
├── src/
│   ├── app.py              # Main Dash application
│   └── utils.py            # Helper functions (API calls, spatial analysis)
│
├── scripts/
│   ├── fetch_transmission_lines.py  # Manual WFS cache refresh
│   ├── fetch_fire_history.py        # Historical wildfire ETL CLI
│   └── fire_history_etl.py          # Testable ETL implementation
│
├── tests/
│   └── test_fire_history_etl.py     # Offline ETL and cache-loader tests
│
├── data/
│   ├── transmission_lines.geojson   # Cached transmission-line layer
│   └── fire_history/                # Generated, ignored ETL caches
│
├── requirements.txt        # Python dependencies
├── runtime.txt            # Python version for deployment
├── render.yaml            # Render deployment configuration
└── README.md              # This file
```

### Key Files

**`src/app.py`**
- Defines dashboard layout (header, filters, map, table, footer)
- Contains all Dash callbacks for interactivity
- Manages color schemes and styling
- Handles data flow between components

**`src/utils.py`**
- `bc_alerts_api()`: Fetches emergency events from BC API
- `bc_wildfires_api()`: Fetches current non-Out wildfire perimeters from ArcGIS
- `retrieve_site_data()`: Loads evacuation site data from CSV
- `check_sites_in_emergencies()`: Performs spatial joins for evacuation and wildfire impacts
- `load_transmission_lines()`: Loads the local transmission-line GeoJSON in EPSG:4326
- `load_fire_history()`: Loads complete local historical web partitions in EPSG:4326 without external requests
- `flag_lines_in_evacuations()`: Flags lines intersecting evacuation polygons
- `flag_lines_in_wildfires()`: Flags lines intersecting active wildfire perimeters
- `flag_lines_in_emergencies()`: Combines both sources into the `in_affected` flag

--

## Architecture Overview

### Data Flow

```
1. Initial Load:
   bc_alerts_api() → Emergency polygons (GeoDataFrame)
   bc_wildfires_api() → Current non-Out wildfire polygons (GeoDataFrame)
   retrieve_site_data() → Site coordinates (DataFrame)
   check_sites_in_emergencies() → Merge data (spatial join across both polygon sources)

2. User Interaction:
   Filter change → Callback triggered
   → Filter data
   → Update map (polygons + markers)
   → Update table (filtered rows)
   → Update metric cards (counts/sums)

3. Map Rendering:
   Filtered sites → Calculate bounding box
   → Determine center/zoom
   → Add polygons (evacuation boundaries + wildfire perimeters)
   → Add markers (affected/unaffected sites)
   → Return Plotly figure
```

### Callback Architecture

The app uses Dash callbacks to create interactivity. Key callbacks:

1. **`refresh_emergency_data`**: Fetches fresh API data on button click
2. **`update_filter_options`**: Dynamically updates filter dropdowns based on city selection
3. **`update_map_and_table`**: Main callback that filters data and updates map + table
4. **`update_metric_cards`**: Calculates and displays total sites/capacity
5. **`reset_filters`**: Clears all filters to default state


## Customization Guide

### Adding a New Filter

**Example: Add a "School District" filter**

1. **Update Layout** (`app.py`):
```python
html.Div([
    html.Label('Filter by School District:', style={'fontWeight': 'bold', ...}),
    dcc.Dropdown(
        id='district-filter',
        options=[{'label': 'All School Districts', 'value': 'all'}] + 
                [{'label': r, 'value': r} for r in sorted(sites_df['school_districts'].unique())],
        value='all',
        clearable=False,
        style={'width': '200px'}
    )
], style={'display': 'inline-block', 'margin-right': '20px'})
```

2. **Add to Callback Inputs** (`update_map_and_table`):
```python
@app.callback(
    [Output('emergency-map', 'figure'), Output('sites-table', 'data')],
    [Input('city-filter', 'value'),
     Input('district-filter', 'value'),  # ADD THIS
     # ... other inputs
    ]
)
def update_map_and_table(city_filter, district_filter, ...):  # ADD PARAMETER
    # Apply filter
    if district_filter != 'all':
        filtered_sites = filtered_sites[filtered_sites['school_districts'] == district_filter]
```

3. **Update Reset Callback**:
```python
@app.callback(
    [Output('city-filter', 'value'),
     Output('district-filter', 'value'),  # ADD THIS
     # ...
    ],
    Input('reset-button', 'n_clicks')
)
def reset_filters(n_clicks):
    return 'all', 'all', ...  # Add 'all' for new filter
```


### Adding a New Metric Card

**Example: Add "Affected Sites" card**

1. **Add Card Component** (in Controls Row):
```python
html.Div([
    html.Div(id='affected-sites-number', style={
        'fontSize': '36px',
        'fontWeight': 'bold',
        'color': COLORS['green'],
        'fontFamily': FONT_FAMILY
    }),
    html.Div('Affected Sites', style={
        'fontSize': '12px',
        'color': COLORS['green'],
        'fontFamily': FONT_FAMILY_REGULAR
    })
], style={
    'display': 'inline-block',
    'padding': '12px 20px',
    'backgroundColor': '#1a1a2e',
    'border': f'2px solid {COLORS["dark_text_secondary"]}',
    'borderRadius': '4px',
    'marginLeft': '20px',
    'minWidth': '120px',
    'textAlign': 'center'
})
```

2. **Update Metric Cards Callback**:
```python
@app.callback(
    [Output('total-sites-number', 'children'),
     Output('total-spaces-number', 'children'),
     Output('affected-sites-number', 'children')],  # ADD THIS
    [Input('city-filter', 'value'), ...]
)
def update_metric_cards(...):
    # Calculate metric
    affected_count = len(filtered_sites[filtered_sites['event_type'].notna()])
    affected_formatted = f"{affected_count:,}"
    
    return total_sites_formatted, total_spaces_formatted, affected_formatted
```


### Adding a New Table Column

**Example: Add "Distance to Event" column**

1. **Calculate the Value** (in data processing):
```python
# In utils.py or app.py processing logic
filtered_sites['distance_to_event'] = filtered_sites.apply(
    lambda row: calculate_distance(row) if pd.notna(row['event_type']) else '',
    axis=1
)
```

2. **Add Column to Table** (`app.py` layout):
```python
dash_table.DataTable(
    id='sites-table',
    columns=[
        {'name': 'Site Name', 'id': 'site_name'},
        {'name': 'City', 'id': 'city'},
        {'name': 'Contact Phone', 'id': 'phone'},
        {'name': 'Max Capacity', 'id': 'max_capacity'},
        {'name': 'Event Type', 'id': 'event_type'},
        {'name': 'Distance (km)', 'id': 'distance_to_event'},  # ADD THIS
    ],
    # ... rest of config
)
```

3. **Include in Table Data** (`update_map_and_table`):
```python
table_columns = ['site_name', 'city', 'phone', 'max_capacity', 'event_type', 'distance_to_event']
table_data = filtered_sites[table_columns].fillna('').to_dict('records')
```


### Changing Color Scheme

**Location:** `app.py` (top of file, after imports)

```python
COLORS = {
    'dark_bg': '#00060e',              # Main background
    'dark_text': '#e4e4e4',            # Primary text
    'dark_text_secondary': '#f5d5b5',  # Secondary text (cards, links)
    'dark_border': '#333',             # Borders
    'dark_header': '#00ff2b',          # Main header text
    'blue': '#00aeff',                 # Accent (hover, active states)
    'green': '#00FF41',                # Success/metrics
    'darkgreen': '#36ba01',            # Buttons
}
```

**To change colors:**
1. Update hex codes in `COLORS` dictionary
2. Changes apply globally across all components
3. For event-specific colors, update `EVENT_COLORS` and `EVENT_LINE_COLORS`:

```python
EVENT_LINE_COLORS = {
    'Fire': 'rgba(255, 80, 80, 0.4)',
    'Flood': 'rgba(80, 150, 255, 0.4)',
    'Landslide': 'rgba(200, 120, 60, 0.4)',
}

EVENT_COLORS = {
    'Alert': 'rgb(246, 200, 176)',
    'Order': 'rgb(251, 159, 157)',
}
```


### Changing Map Style

**Location:** `update_map_and_table` callback in `app.py`

```python
fig.update_layout(
    mapbox=dict(
        style='open-street-map',  # CHANGE THIS
        center=dict(lat=center_lat, lon=center_lon),
        zoom=zoom_level
    ),
    # ...
)
```

**Available Styles:**
- `'open-street-map'` - Default, detailed street view
- `'carto-darkmatter'` - Dark theme (good for dark mode)
- `'carto-positron'` - Light theme
- `'stamen-terrain'` - Topographic
- `'stamen-toner'` - High contrast B&W

**For custom Mapbox styles:**
1. Get free API key from [mapbox.com](https://mapbox.com)
2. Use: `style='mapbox://styles/mapbox/dark-v10'`
3. Add: `accesstoken='YOUR_MAPBOX_TOKEN'`


### Changing Fonts

**Location:** `app.py` (after COLORS definition)

```python
FONT_FAMILY = "'Helvetica Neue Bold', 'Helvetica Neue', Helvetica, Arial, sans-serif"  # Headers
FONT_FAMILY_REGULAR = "'Helvetica Neue', Helvetica, Arial, sans-serif"  # Body text
```

**To change:**
1. Replace font names with your preferred fonts
2. Ensure fonts are web-safe or include web font imports in `app.index_string`
3. Headers use `FONT_FAMILY` (bold)
4. Regular text uses `FONT_FAMILY_REGULAR`

**Example - Using Google Fonts:**
```python
# Add to app.index_string <head> section:
<link href="https://fonts.googleapis.com/css2?family=Roboto:wght@400;700&display=swap" rel="stylesheet">

# Update font variables:
FONT_FAMILY = "'Roboto', sans-serif"
FONT_FAMILY_REGULAR = "'Roboto', sans-serif"
```


### Understanding Callbacks

Dash callbacks create interactivity by linking inputs (user actions) to outputs (component updates).

**Basic Structure:**
```python
@app.callback(
    Output('component-id', 'property'),  # What to update
    Input('trigger-id', 'property')      # What triggers the update
)
def callback_function(input_value):
    # Process input
    result = do_something(input_value)
    # Return value updates the output
    return result
```

**Multiple Inputs/Outputs:**
```python
@app.callback(
    [Output('map', 'figure'), Output('table', 'data')],  # Update 2 things
    [Input('filter1', 'value'), Input('filter2', 'value')]  # Triggered by 2 inputs
)
def update_both(filter1_val, filter2_val):
    # Process both inputs
    fig = create_figure(filter1_val, filter2_val)
    table = create_table(filter1_val, filter2_val)
    return fig, table  # Must match number of Outputs
```

**State (access without triggering):**
```python
@app.callback(
    Output('result', 'children'),
    Input('submit-button', 'n_clicks'),
    State('input-box', 'value')  # Read value but don't trigger on change
)
def submit_form(n_clicks, input_value):
    # Only triggered by button click, but can read input value
    return f"You submitted: {input_value}"
```

**Callback Chain in This App:**

```
User clicks filter
    ↓
update_map_and_table triggered
    ↓
Filters data → Creates figure + table
    ↓
update_metric_cards triggered (by same input)
    ↓
Calculates metrics
    ↓
Both callbacks return → UI updates
```


## Data Sources

### BC Emergency API
- **Endpoint**: `https://services6.arcgis.com/ubm4tcTYICKBpist/ArcGIS/rest/services/Evacuation_Orders_and_Alerts/FeatureServer/0/query`
- **Format**: GeoJSON
- **Refresh**: On-demand (Refresh button) or page reload
- **Fields Used**: 
  - `EVENT_NAME`: Name of emergency event
  - `EVENT_TYPE`: Fire, Flood, Landslide, etc.
  - `ORDER_ALERT_STATUS`: Order or Alert
  - `geometry`: Polygon boundaries
  - `event_id`, `issuing_agency`, `date_modified`, etc.

### Site Data
- **Source**: `https://raw.githubusercontent.com/vanislekahuna/bc-cc-maps/refs/heads/main/data/synth_data.csv`
- **Format**: CSV
- **Fields Used**:
  - `facility_name` → `site_name`
  - `latitude` → `lat`
  - `longitude` → `lon`
  - `total_spaces` → `max_capacity`
  - `city`, `phone`

**To update site data:**
1. Edit CSV in GitHub repository
2. Push changes
3. Dashboard automatically uses updated data on next load


## Wildfire Perimeters

### Data Source

- **Source**: [BC Data Catalogue - BC Wildfire Fire Perimeters - Current](https://catalogue.data.gov.bc.ca/dataset/bc-wildfire-fire-perimeters-current)
- **API**: `https://services6.arcgis.com/ubm4tcTYICKBpist/arcgis/rest/services/BCWS_FirePerimeters_PublicView/FeatureServer/0/query`
- **Location API**: `https://services6.arcgis.com/ubm4tcTYICKBpist/arcgis/rest/services/BCWS_ActiveFires_PublicView/FeatureServer/0/query` supplies `GEOGRAPHIC_DESCRIPTION`, joined by `FIRE_YEAR` and `FIRE_NUMBER`. Incident names are not used.
- **Format**: GeoJSON in EPSG:4326, retrieved directly at startup and when **Refresh Data** is clicked. Requests use timeouts and 1,000-feature pagination.
- Only features with `FIRE_STATUS` other than `Out` are requested and retained. The status filter is also applied at the spatial-analysis boundary.

### Map and Toggle Behavior

- Every retained perimeter has a red outline. Fill colors are translucent red for **Out of Control**, yellow for **Being Held**, and green for **Under Control**; other non-Out statuses use a neutral grey fallback.
- Tooltips show `LOCATION` from `GEOGRAPHIC_DESCRIPTION` first (`N/A` when unmatched), followed by `FIRE_NUMBER`, `FIRE_SIZE_HECTARES`, `FIRE_STATUS`, `SOURCE`, `TRACK_DATE`, and `LOAD_DATE`. ArcGIS epoch-millisecond dates are displayed as UTC date/time strings.
- Startup and refresh logs print each wildfire after the evacuation events as `Wildfire: <location> | Fire Number: <number> | Status: <status>`.
- Clicking a perimeter opens its valid HTTP(S) `FIRE_URL` in a new tab using a clientside Dash callback.
- Wildfire polygons are drawn alongside evacuation polygons. When **Display evacuation zones** is enabled, affected sites from either source are shown in the existing affected-site markers, table, filters, and metric cards; unaffected sites are filtered out. Transmission lines intersecting either source are highlighted through the combined `in_affected` flag, while the base line layer remains visible.

## Historical Wildfire ETL

### Purpose and application boundary

`scripts/fetch_fire_history.py` builds a local historical wildfire cache from BC's official geospatial APIs. It is an API ETL, not an HTML scraper. The analytical and web caches are read from disk; Dash callbacks do not query the historical WFS or ArcGIS service. `src/app.py` loads the available web partitions into `fire_history_geodf` at startup, without changing the dashboard layout or existing current-wildfire behavior.

Set `FIRE_HISTORY_YEARS` to a comma-separated list such as `2020,2021,2022` to limit startup memory. If it is unset, all complete web partitions are loaded. A missing cache logs an informational message and returns an empty GeoDataFrame; an invalid year setting fails clearly. Incomplete or unreadable partitions are logged and skipped rather than treated as valid cache data. Restart the Dash process after generating or changing partitions; the existing refresh button does not fetch or reload historical data.

### Verified source and retrieval metadata

Metadata was verified on **2026-12-27** using small official metadata/sample requests:

- **Catalogue dataset**: [BC Wildfire Fire Perimeters - Historical](https://catalogue.data.gov.bc.ca/dataset/bc-wildfire-fire-perimeters-historical), dataset ID `22c7cb44-1463-48f7-8e47-88857f207702`.
- **Catalogue API**: `https://catalogue.data.gov.bc.ca/api/3/action/package_show?id=bc-wildfire-fire-perimeters-historical`.
- **Primary feature API (all ingestion)**: WFS 2.0.0 at `https://openmaps.gov.bc.ca/geo/pub/WHSE_LAND_AND_NATURAL_RESOURCE.PROT_HISTORICAL_FIRE_POLYS_SP/ows`.
- **WFS type name**: `pub:WHSE_LAND_AND_NATURAL_RESOURCE.PROT_HISTORICAL_FIRE_POLYS_SP`.
- **WFS schema request**: the same endpoint with `service=WFS&request=DescribeFeatureType&version=2.0.0&typeNames=pub:WHSE_LAND_AND_NATURAL_RESOURCE.PROT_HISTORICAL_FIRE_POLYS_SP`.
- **ArcGIS metadata**: `https://delivery.maps.gov.bc.ca/arcgis/rest/services/whse/bcgw_pub_whse_land_and_natural_resource/MapServer/6?f=json`. Layer 6 is `BC Wildfire Fire Perimeters - Historical`, feature class `WHSE_LAND_AND_NATURAL_RESOURCE.PROT_HISTORICAL_FIRE_POLYS_SP`.
- **Available-year metadata only**: `https://delivery.maps.gov.bc.ca/arcgis/rest/services/whse/bcgw_pub_whse_land_and_natural_resource/MapServer/6/query` with `returnDistinctValues=true`, `outFields=FIRE_YEAR`, and `returnGeometry=false`. This small query is used only by `list --available`; WFS remains the sole feature-ingestion API because WFS has no distinct-year operation.

The WFS capabilities and sample responses verified JSON GeoJSON output, `CQL_FILTER` server-side year filtering, `startIndex`/`count` pagination, `sortBy=OBJECTID`, `numberMatched`/`numberReturned`, and declared CRS metadata. The default/source CRS is **EPSG:3005 (NAD83 / BC Albers)**; EPSG:4326 is also supported. Sample EPSG:3005 coordinates were easting/northing and sample EPSG:4326 coordinates were longitude/latitude. No coordinate swap is applied. WFS reports `PagingIsTransactionSafe=FALSE`, so the ETL uses stable ordering, consistent totals, page hashes, OBJECTID checks, and checksum-verified checkpoints; a changing or repeated page fails instead of silently publishing inconsistent data.

ArcGIS metadata independently reported `maxRecordCount=1000`, supported query formats `JSON, geoJSON, PBF`, pagination support, and source spatial reference `wkid=102190`, `latestWkid=3005`. Its distinct-year response contained 1917–2024 at verification time; this is metadata, not a hard-coded ETL year list.

The catalogue states that the dataset contains seasons before the current year, may be updated periodically, and merges the previous year's perimeters on **April 1**. No fixed refresh schedule is encoded. The licence is **Open Government Licence - British Columbia**. The catalogue explicitly says the perimeters are **not to be used for legal purposes**.

### Verified fields and schema mapping

The WFS `DescribeFeatureType` and ArcGIS layer metadata confirm these fields; the ETL does not assume a generic fire schema:

| Field | Meaning and treatment |
| --- | --- |
| `FIRE_YEAR` | Required integer fire year; server-filtered and checked again on every feature. |
| `FIRE_NUMBER` | Required string fire identifier; retained as a string. |
| `VERSION_NUMBER` | Nullable integer version; every version is retained. |
| `OBJECTID` | Required integer source row identifier; duplicates are rejected as integrity/pagination errors. |
| `FIRE_SIZE_HECTARES` | Source-reported fire size in hectares; retained unchanged as a numeric value. |
| `FEATURE_AREA_SQM` | Source-reported polygon area in square metres; retained. |
| `FEATURE_LENGTH_M` | Source-reported perimeter length in metres; retained. |
| `SHAPE` | Polygon/multi-polygon geometry; full-resolution analytical geometry is retained. |

Cause, label, source, GPS/load/fire dates, creation method, feature code, and other returned scalar attributes are also retained. `calc_area_ha` and `calc_length_m` are derived from geometry in EPSG:3005; they do not overwrite the source-reported fields. `duplicate_fire_number` and `duplicate_version` flags make repeated identifiers and overlapping versions visible. Source date strings are preserved.

### Installation and CLI

Use Python 3.11 or newer and install the project dependencies, including the pinned GeoParquet dependency:

```bash
cd projects/bc_emergency_mgmt_map
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Examples (run from `projects/bc_emergency_mgmt_map`):

```bash
# Metadata-only year listing and local partition inventory
python scripts/fetch_fire_history.py list --available
python scripts/fetch_fire_history.py list --cached

# Schema plus a two-feature sample; creates no files
python scripts/fetch_fire_history.py fetch --year 1917 --dry-run --sample-size 2

# One year, with explicit reliability settings
python scripts/fetch_fire_history.py fetch --year 2020 --page-size 500 --timeout 60 --retries 3

# Inclusive range; valid existing partitions are skipped
python scripts/fetch_fire_history.py fetch --start-year 2019 --end-year 2021

# Explicitly rebuild stale or existing partitions
python scripts/fetch_fire_history.py fetch --year 2020 --stale-days 30
python scripts/fetch_fire_history.py fetch --year 2020 --force

# Alternate output and web-export settings
python scripts/fetch_fire_history.py fetch --year 2020 \
  --output-dir /tmp/fire-history \
  --simplify-tolerance 10 --coordinate-precision 5
```

`--page-size`, `--timeout`, `--retries`, `--backoff-factor`, `--max-backoff`, `--request-delay`, and `--output-dir` are configurable. Requests are sequential and include a descriptive User-Agent. Retries use bounded exponential backoff with jitter; HTTP 429 and transient 5xx responses are retryable, while other client errors fail immediately. The CLI returns nonzero on request, validation, checkpoint, or publication failure. There is no implicit all-history command.

### Output layout and manifests

```text
data/fire_history/
├── raw/fire_year=<year>/
│   ├── checkpoint.json
│   └── pages/page_*.json
├── processed/fire_year=<year>/
│   ├── data.parquet
│   └── manifest.json
├── web/fire_year=<year>/
│   ├── data.parquet
│   └── manifest.json
└── aggregates/                 # Reserved for a separately approved derived analysis
```

Raw pages and checkpoints are ignored by git. Each raw page is written before its checkpoint update and has a SHA-256 checksum. A resume verifies the checkpoint schema, year, endpoint, page size, page inventory, hashes, totals, and OBJECTIDs. Orphaned, missing, repeated, or corrupted pages require `--force`; they are never silently accepted. A complete raw checkpoint can rebuild a missing processed partition without another feature download.

Processed and web partitions are staged in sibling temporary directories and published with an atomic directory replacement. The manifest is written last and contains the source endpoint/query parameters, retrieval timestamp, fire year, feature count, original and stored CRS, schema version/mapping, validation results, and Parquet byte count/SHA-256. A failed publication preserves the previous valid partition. ETL publication and inventory checks require a complete manifest and matching file integrity information; the Dash loader also requires a complete supported manifest and a readable Parquet file with a declared CRS.

### CRS, geometry, and duplicate rules

- Analytical GeoParquet is full-resolution **EPSG:3005**. Area and length are calculated there, not in geographic degrees.
- Web GeoParquet is derived only after the analytical partition is published. It uses Shapely `simplify(..., preserve_topology=True)` in EPSG:3005 (default **10 m**), transforms locally to **EPSG:4326**, and rounds x/y to **5 decimal places**. Simplification is per feature and does not dissolve features or guarantee shared topology between separate fires. Analytical geometries are not simplified or rounded.
- The declared response CRS is required. Coordinates are screened against broad BC envelopes in EPSG:3005 and EPSG:4326; suspicious bounds, non-finite coordinates, or axis-order problems fail loudly. The envelopes are validation checks, not a clip.
- Null/empty geometries retain their attributes with null geometry and are counted. Invalid polygons are repaired explicitly with logged `buffer(0)`; repair counts and unresolved cases are recorded. Malformed or non-polygonal source geometries fail rather than being silently discarded.
- Missing/mismatched years and duplicate OBJECTIDs fail the partition. Repeated pages, changing totals, and checksum failures also fail. Duplicate `FIRE_NUMBER` values and overlapping `VERSION_NUMBER` values are retained and flagged; no latest-version selection, dissolve, or attribute loss is performed.
- Source-versus-calculated area/length differences are reported as validation warnings because historical source measurements can be rounded or otherwise inconsistent.

### Incremental refresh and deployment cache

By default, a selected year with valid processed and web partitions is skipped. A missing processed partition is fetched; a missing or explicitly stale web partition is rebuilt locally from the analytical Parquet. `--stale-days N` opts into age-based staleness, and `--force` rebuilds the selected raw checkpoint and both outputs. This avoids downloading unrelated years or the entire history.

**Render's filesystem is ephemeral.** Generated files are ignored and are not currently committed or automatically downloaded during the Render build. Consequently, a fresh Render instance has no historical cache until a deployment mechanism is approved and configured. Choose one of these explicitly before relying on historical data in production:

1. Build-time generation for a small, approved set of years with a persistent cache/artifact mechanism.
2. A release artifact or persistent object storage containing validated processed/web partitions, downloaded during deployment.
3. Deliberately committing small reviewed web partitions after measuring repository size and changing the ignore policy.

Until then, the application preserves its existing behavior and logs that the historical cache is missing. The local-only loader needs no additional Render outbound domain. If build-time generation is selected, separately approve and add the required WFS/ArcGIS domains to `render.yaml`; do not broaden outbound access for the cache loader itself. The manual workflow at `.github/workflows/fire-history-etl.yml` is `workflow_dispatch` only, defaults to a non-writing dry run, has no schedule, and never commits generated data. When explicitly run with `dry_run=false`, it can upload processed/web files as a short-lived GitHub artifact for review; this is not a deployment or a commit.

### Reproduction, validation, and limitations

```bash
# Offline tests; no network required
python -m unittest discover -s tests -v

# Small live metadata/sample check
python scripts/fetch_fire_history.py fetch --year 1917 --dry-run --sample-size 2

# Inspect a generated cache and its integrity manifests
python scripts/fetch_fire_history.py list --cached --output-dir /tmp/fire-history
```

A limited live end-to-end smoke test was run for **1917**, after a hits-only query reported one feature. It fetched one WFS page, published and reread both GeoParquet outputs, verified their manifests/CRS/checksums, and loaded the web partition through `load_fire_history()`. A second identical invocation skipped the valid partitions without refetching features, and `list --cached` reported both partitions valid. The temporary output occupied about **96 KiB** on disk (22,252-byte analytical Parquet and 18,850-byte web Parquet) and was removed. No full historical download was run and no generated data was committed.

Historical accuracy and completeness vary by source and season. These perimeters are not legal, survey-grade, or emergency-response authoritative data. WFS pagination is not transaction-safe, source totals can change during a run, and invalid/empty historical records may require review. Run only one ETL writer per output directory; checkpointing does not provide cross-process locking. Web simplification is for mapping only, not area/length analysis. The optional transmission-line kilometre aggregate is intentionally not implemented in this change; it requires a separate review of corridor/owner fields and approval after the core cache is adopted.

## Transmission Lines

### Data Source and Local Cache

- **Source**: [BC Data Catalogue - BC Transmission Lines](https://catalogue.data.gov.bc.ca/dataset/bc-transmission-lines)
- **WFS endpoint**: `https://openmaps.gov.bc.ca/geo/pub/WHSE_BASEMAPPING.GBA_TRANSMISSION_LINES_SP/ows`
- **Cached file**: `data/transmission_lines.geojson` (EPSG:4326)
- The Dash app reads only the local cache at runtime. It does not contact `openmaps.gov.bc.ca`, so no additional Render outbound domain is required.
- Voltage attributes are stripped from the public layer by agreement with BC Hydro. Hover text includes the non-null attributes that are available, such as circuit name, owner, length, and source date.

### Manual Refresh

From `projects/bc_emergency_mgmt_map`, run:

```bash
python scripts/fetch_transmission_lines.py
```

The script uses request timeouts and `startIndex`/`count` pagination, validates the GeoJSON features, checks coordinates against rough BC bounds, and swaps apparent latitude/longitude axis order before saving. It retains every fetched feature and rounds coordinates to five decimal places to limit map payload size. The map uses two aggregated line traces and attaches full hover text at one representative point per segment instead of duplicating it at every vertex. The script prints the final feature count and file size. Run it manually when the source data needs refreshing, then commit the updated GeoJSON; there is no automated or runtime fetch.

### Affected-Area Highlighting

All cached lines are always drawn as a thin, low-opacity slate grey base layer (`#64748B`, width 2). Checking **Display evacuation zones** adds a width-4 `#f5d5b5` overlay only for lines whose combined `in_affected` flag is true, meaning they intersect either an evacuation zone or a non-Out wildfire perimeter. Unchecking the box removes the overlay and restores the base-only view. The existing map callback and toggle control this behavior; no separate map or toggle is used.

The footer includes the attribution: “Contains data licensed under the Open Government Licence - British Columbia”, with links to the BC Data Catalogue transmission-line and wildfire-perimeter dataset pages.

## Deployment

### Deploy to Render

1. **Push code to GitHub** (if not already)

2. **Sign up at [render.com](https://render.com)** and connect GitHub

3. **Create New Web Service:**
   - Repository: `vanislekahuna/vanislekahuna.github.io`
   - Branch: `master`
   - Root Directory: `projects/bc_emergency_mgmt_map`
   - Build Command: `pip install -r requirements.txt`
   - Start Command: `python src/app.py`

4. **Configure:**
   - Region: `eu-central-1` (AWS European data centre in Frankfurt, Germany)
   - Instance Type: Free

5. **Deploy** - Takes 5-10 minutes

6. **Access** at your Render URL

### Auto-Deploy
Every `git push origin master` command automatically triggers redeployment (~5 min)


## Common Issues

### Map Not Loading
- **Cause**: Network issue or API timeout
- **Fix**: Check browser console for errors, refresh page

### Filters Not Working
- **Cause**: Data type mismatch or missing values
- **Fix**: Check that filter columns exist in data, ensure proper data types

### Slow Performance
- **Cause**: Too many polygons/sites rendering
- **Fix**: Consider implementing pagination or reducing polygon complexity

### Deployment Fails on Render
- **Cause**: Missing dependencies or wrong Python version
- **Fix**: Verify `requirements.txt` and `runtime.txt` are correct


## Future Enhancements

- [ ] Address search with radius filtering
- [ ] Email/SMS alerts for new events
- [ ] Mobile app version
- [ ] Multi-language support
- [ ] Accessibility improvements (WCAG compliance)
- [ ] Export map as PDF/image
- [ ] Admin panel for site management


## Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

1. Fork the repository
2. Create your feature branch (`git checkout -b feature/AmazingFeature`)
3. Commit your changes (`git commit -m 'Add some AmazingFeature'`)
4. Push to the branch (`git push origin feature/AmazingFeature`)
5. Open a Pull Request


## Acknowledgments

- BC Emergency Management for providing open data
- BC Wildfire Service for providing current wildfire perimeter data
- OpenStreetMap contributors for map tiles
- Plotly/Dash community for excellent documentation
- All emergency responders and volunteers keeping BC safe


## License

This project is licensed under the [MIT License](https://mit-license.org/).

```
Copyright (c) 2025 Ruiz Rivera
```


## Contact

**Project Maintainer**: Ruiz Rivera  
**Website**: [vanislekahuna.github.io](https://vanislekahuna.github.io)  
**Dashboard**: [vanislekahuna-github-io.onrender.com](https://vanislekahuna-github-io.onrender.com/)

---

*Built with ❤️ for British Columbia*
```