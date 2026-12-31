# AIM5012: NYC 311 Smart Complaint Explorer

**[Open the live dashboard](https://himanshilnu.github.io/NYC-311-Smart-Complaint-Explorer-With-AI-Assistance/)** (runs in the browser, nothing to install)

An analytics pipeline built on top of NYC's public 311 service-request data: PostgreSQL (with pgvector) as the data store, a Model Context Protocol (MCP) tool server exposing 9 typed query tools, a FastAPI bridge that re-exposes those tools as plain REST endpoints, and a static browser dashboard on top. See `AIM5012_NYC311_Final_Report.docx` for the full write-up (architecture, methods, results) and `schema.sql` for the complete, commented database schema.

AI coding tools were used to help with parts of the implementation and documentation during development; see the Acknowledgment section of the final report.

## Datasets used

**No data in this project is simulated.** Everything is real, publicly sourced data from two places, joined by date and by geography:

| Source | Link | What it provides |
|---|---|---|
| NYC 311 Service Requests (NYC Open Data / Socrata) | https://data.cityofnewyork.us/Social-Services/311-Service-Requests-from-2010-to-Present/erm2-nwe9 | Complaint records: type, sub-type, agency, location, timestamps |
| NOAA Climate Data Online, Central Park station `GHCND:USW00094728` | https://www.ncdc.noaa.gov/cdo-web/ | Daily weather: temperature, precipitation, snowfall, wind, fog/thunder/hail flags |

The two are merged and geographically enriched (borough + named "major area" assigned by spatially matching each complaint's coordinates against NYC neighborhood boundary files) before loading into Postgres. The dataset currently covers January 2025 through July 2026 — 5,281,230 rows total, of which the original January–December 2025 slice (3,098,017 rows) is kept as a separate, permanently stable baseline. See `scripts/` and "Data pipeline" below for exactly how each stage runs, and `AIM5012_NYC311_Final_Report.docx` Section II-E for the full methodology.

## Database extensions used

- **pgvector** — adds the `VECTOR` column type and the `<->` nearest-neighbor distance operator, used by `problem_detail_embeddings` (see `schema.sql`) to power semantic ("search by meaning") complaint lookup. https://github.com/pgvector/pgvector

## Database schema

The complete schema — `staging_311` (every column commented with its meaning and data source), `problem_detail_embeddings`, all 10 dashboard views, and the indexes actually used — is in [`schema.sql`](./schema.sql). Apply it to a fresh database with:

```bash
createdb nyc311
psql -U postgres -d nyc311 -f schema.sql
```

`schema.sql` defines structure only, not data — see "Data pipeline" below to actually load rows. Each view's permanently 2025-scoped twin (e.g. `kpi_summary_2025`, used by the dashboard's "2025 only" toggle) is defined in `scripts/create_2025_scoped_views.sql` rather than duplicated in `schema.sql`, to keep one source of truth for the aggregation logic.

## Architecture

```
Browser (dashboard/)
   -> dashboard/app.js (fetch)
   -> nyc311_mcp_bridge.py   (FastAPI, translates HTTP -> MCP tool calls)
   -> nyc311_mcp_server.py   (MCP server, FastMCP, 9 tools)
   -> PostgreSQL "nyc311" database (staging_311 + problem_detail_embeddings + 10 views)
   -> results flow back up as JSON -> rendered as charts / map / Ask-bar answers
```

One tool uses a machine-learning model directly: `search_complaints_by_meaning`, which embeds a free-text query with a `sentence-transformers` model and runs a pgvector nearest-neighbor search against `problem_detail_embeddings` to match it to real complaint sub-types (e.g. "loud parties" → "Loud Music/Party") without requiring exact keyword overlap.

| Component | File | What it does |
|---|---|---|
| Data layer | PostgreSQL `nyc311` database | `staging_311` (5.28M rows) + `problem_detail_embeddings` (pgvector) + 10 dashboard views (each with a `_2025`-scoped twin) |
| Backend / tool layer | `nyc311_mcp_server.py` | MCP server (FastMCP), 9 tools — see the module docstring for the full list |
| API / integration layer | `nyc311_mcp_bridge.py` | FastAPI app; launches the MCP server as a subprocess over stdio and re-exposes each tool as a REST `GET` endpoint, CORS-enabled |
| Output/demo layer | `dashboard/` (`index.html`, `app.js`, `style.css`) | Static frontend, no build step; reads live from the bridge. Not required for the graded backend scope, included to show the pipeline end-to-end |

## Comments in the code

Every source file has a header comment covering its purpose, data sources, and any database extension it depends on. Every MCP tool in `nyc311_mcp_server.py` has a docstring (what it does, when to use it, what each parameter means) plus type-hinted parameters. Trickier bits of logic have a short inline comment where it wasn't obvious what or why.

## How to set up and run

**Requirements:** a local PostgreSQL instance (with the `pgvector` extension available to install) and a Python environment with `mcp`, `psycopg2-binary`, `pgvector`, `sentence-transformers`, `fastapi`, and `uvicorn` installed. No `requirements.txt` is included; install these packages with `pip install "mcp<2" psycopg2-binary pgvector sentence-transformers fastapi uvicorn`.

### 1. Create the database and schema

```bash
createdb nyc311
psql -U postgres -d nyc311 -f schema.sql
```

### 2. Data pipeline (load real data)

To reproduce the dataset from scratch against your own Postgres instance:

```bash
# Pull raw data for a date range not yet loaded (defaults to "since your
# newest loaded date, through today")
python scripts/pull_311_2026.py
python scripts/pull_weather_2026.py

# Merge the two into one CSV shaped for the geo-enrichment step
python scripts/merge_311_weather_2026.py

# Geo-enrich (assigns borough + nyc_major_area by spatially matching
# lat/lng against NYC neighborhood boundary files). This step is a
# Jupyter notebook, 311_data_cleaning-Copy2.ipynb, run by hand -- it is
# the one part of the pipeline not yet a plain script, and the notebook
# itself is not included in this code submission (it depends on local NYC
# NTA boundary shapefiles rather than being self-contained). To make the
# geo-enrichment step callable from daily_update.py instead, do the
# one-time conversion described in scripts/SETUP_daily_update.md
# (nbconvert the notebook to scripts/geo_enrich_auto.py).

# Load the cleaned, enriched CSV into staging_311 (safe to re-run --
# already-loaded rows are skipped, not duplicated)
python scripts/load_2026_gap_to_postgres.py

# Populate/refresh the semantic-search embeddings table
python embed_complaints.py
```

Going forward, once the one-time notebook conversion above is done, `python scripts/daily_update.py` runs the whole sequence automatically for whatever is missing since the last load.

`nyc311_mcp_server.py` reads its Postgres settings from the `PGPASSWORD`, `PGDATABASE`, `PGUSER`, `PGHOST` and `PGPORT` environment variables (defaults: `nyc311`, `postgres`, `localhost`, `5432`; no default password). Set `PGPASSWORD` before starting the bridge. `embed_complaints.py` and the loaders in `scripts/` still have their settings hardcoded — update those if your local setup differs.

### 3. Start the backend

```bash
# Starts the bridge, which also launches nyc311_mcp_server.py as a subprocess
python -m uvicorn nyc311_mcp_bridge:app --host 127.0.0.1 --port 8000
```

To run only the MCP server, straight from GitHub (needs `uv` and `git`; Postgres must be running locally):

```bash
uvx --python 3.12 --from "git+https://github.com/HimanshiLnu/NYC-311-Smart-Complaint-Explorer-With-AI-Assistance.git#subdirectory=NYC311_Smart_Complaint_explorer" nyc311-mcp-server
```

### 4. Verify it's working

```bash
python test_bridge_demo.py
```

This calls the backend endpoints (KPI summary, borough volume, top complaint types, filtered stats, semantic search, plus one intentionally-invalid request to confirm error handling) and cross-checks each response against reference values already confirmed correct during development (3,098,017 total 2025 complaints; hotspot area = "Northeast Bronx"; etc.). It prints a pass/fail log and exits non-zero on any failure.

### 5. (Optional) View the dashboard

```bash
cd dashboard && python -m http.server 5500
# then open http://127.0.0.1:5500/index.html
```

### 6. (Optional) Update the public version

The GitHub Pages version has no backend. `dashboard/static-api.js` answers the dashboard's requests in the browser from saved totals in `dashboard/data/`. After the database changes, save them again and commit the folder:

```bash
python scripts/export_static.py
```

## Repository contents

```
nyc311_mcp_server.py     MCP server / core backend logic (9 tools) -- start here
nyc311_mcp_bridge.py     REST API bridge (FastAPI)
embed_complaints.py      Populates the semantic-search embeddings table
test_bridge_demo.py      Verification / demo script
schema.sql               Full, commented database schema
scripts/                 Data pipeline: pull, merge, geo-enrich, load, daily update, static export
add_area_locations_view.sql                   Source for the area_locations view
add_complaint_vs_temperature_by_type_view.sql Source for the complaint_vs_temperature_by_type view
dashboard/                Static frontend (not required for the graded backend scope)
AIM5012_NYC311_Final_Report.docx  Full written report (IEEE format)
```

## Known limitations

- No authentication or multi-user support; everything runs on `localhost`.
- Semantic search matches at the complaint-*type* level, not full free-form questions.
- Verification is manual/scripted (`test_bridge_demo.py`), not backed by continuous integration.
