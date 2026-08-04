"""
One script to bring staging_311 up to date: finds the newest data already
loaded, pulls everything since then from NYC Open Data + NOAA, cleans and
geo-enriches it, loads it, refreshes the "Till Now" dashboard views, and
re-embeds any new complaint types.

Requires the one-time setup in SETUP_daily_update.md first (converting the
cleaning notebook to scripts/geo_enrich_auto.py).

Run whenever you want fresh data:
    C:\\pyenv\\nyc311\\Scripts\\python.exe scripts\\daily_update.py

--- Why this pulls through "today minus a settle lag" instead of through
today itself ---
NOAA's Central Park weather isn't always finalized same-day (sometimes not
for 1-3 days). If this script loaded today's 311 complaints with null
weather and re-running later never revisits already-loaded rows (it can't,
since it only appends new unique_key values), those rows would be
permanently stuck with missing weather. Simplest fix: never load a day
until it's old enough that NOAA has reliably published it. SETTLE_LAG_DAYS
controls that buffer -- the dashboard will always be current through
"today minus SETTLE_LAG_DAYS", not through today itself. That's an honest
tradeoff, not a bug: a live view that's a few days behind but always
correct beats one that's current but silently missing weather on its most
recent rows.

--- What this does NOT do ---
This only pulls the *unsuffixed* "Till Now" views up to date -- it refreshes
kpi_summary, monthly_seasonal_trends, complaint_vs_temperature,
day_night_distribution, area_agency_heatmap, bottleneck_analysis, and
service_performance_summary (all materialized). It does not touch the
"_2025" views at all, since every row this script ever loads has
created_timestamp >= the 2025/2026 boundary those views filter on -- new
data can never change what's already inside a 2025-only view.
"""

import csv
import io
import os
import re
import subprocess
import sys
import time
from datetime import date, datetime, timedelta

import psycopg2
import requests

HERE = os.path.dirname(__file__)
sys.path.insert(0, HERE)

# ---- Configuration ----
DB_CONFIG = dict(dbname="nyc311", user="postgres", password="YOUR_PASSWORD", host="localhost", port=5432)
SETTLE_LAG_DAYS = 3  # never load data newer than (today - this many days)

SOCRATA_DOMAIN = "data.cityofnewyork.us"
DATASET_ID = "erm2-nwe9"
SOCRATA_APP_TOKEN = os.environ.get("SOCRATA_APP_TOKEN", "")

NOAA_TOKEN = os.environ.get("NOAA_TOKEN", "")
STATION_ID = "GHCND:USW00094728"  # Central Park, NY

SELECT_COLUMNS = [
    "unique_key", "created_date", "closed_date", "agency", "agency_name",
    "complaint_type", "descriptor", "location_type", "address_type",
    "status", "resolution_description", "resolution_action_updated_date",
    "open_data_channel_type", "latitude", "longitude", "borough",
]

DATATYPE_MAP = {
    "AWND": "avg_wind_speed", "PRCP": "precipitation", "SNOW": "snowfall",
    "TAVG": "temp_avg", "TMAX": "temp_max", "TMIN": "temp_min",
    "WSF2": "wind_speed_2min", "WSF5": "wind_speed_5sec",
    "WT01": "fog", "WT02": "heavy_fog", "WT03": "thunder", "WT05": "hail", "WT08": "smoke_haze",
}
FLAG_COLUMNS = {"fog", "heavy_fog", "thunder", "hail", "smoke_haze"}

# The "Till Now" materialized views that need a manual REFRESH after new
# rows are inserted (plain VIEWs re-compute themselves on every query, so
# borough_volume/area_locations/complaint_vs_temperature_by_type don't need
# anything done to them).
MATERIALIZED_VIEWS_TO_REFRESH = [
    "kpi_summary",
    "monthly_seasonal_trends",
    "complaint_vs_temperature",
    "day_night_distribution",
    "area_agency_heatmap",
    "bottleneck_analysis",
    "service_performance_summary",
]


def normalize(name: str) -> str:
    name = re.sub(r"[^\w\s]", "", name)
    return re.sub(r"_+", "_", name.strip().lower().replace(" ", "_"))


def get_since_date(conn) -> date:
    cur = conn.cursor()
    cur.execute("SELECT MAX(created_timestamp) FROM staging_311;")
    max_ts = cur.fetchone()[0]
    cur.close()
    if max_ts is None:
        raise SystemExit("staging_311 is empty -- this script only handles incremental "
                          "updates, run the initial load first.")
    # Start the day *after* the newest row already loaded, to avoid re-pulling
    # a partial day (ON CONFLICT DO NOTHING makes overlap safe either way,
    # but this keeps the pulls smaller).
    return (max_ts + timedelta(days=1)).date()


def pull_311(start: date, end: date) -> str:
    print(f"[1/6] Pulling 311 records {start} -> {end}...")
    out_path = os.path.join(HERE, "_daily_311.csv")
    url = f"https://{SOCRATA_DOMAIN}/resource/{DATASET_ID}.json"
    headers = {"X-App-Token": SOCRATA_APP_TOKEN} if SOCRATA_APP_TOKEN else {}
    offset, total = 0, 0
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = None
        while True:
            resp = requests.get(url, headers=headers, params={
                "$select": ",".join(SELECT_COLUMNS),
                "$where": f"created_date between '{start.isoformat()}T00:00:00' and '{end.isoformat()}T23:59:59'",
                "$order": "created_date",
                "$limit": 50000,
                "$offset": offset,
            }, timeout=60)
            resp.raise_for_status()
            page = resp.json()
            if not page:
                break
            if writer is None:
                writer = csv.DictWriter(f, fieldnames=SELECT_COLUMNS)
                writer.writeheader()
            for row in page:
                writer.writerow({c: row.get(c, "") for c in SELECT_COLUMNS})
            total += len(page)
            offset += 50000
            time.sleep(0.2)
    print(f"      {total:,} rows")
    return out_path if total else None


def pull_weather(start: date, end: date) -> str:
    print(f"[2/6] Pulling Central Park weather {start} -> {end}...")
    if not NOAA_TOKEN:
        raise SystemExit("NOAA_TOKEN is not set -- see scripts/pull_weather_2026.py's docstring.")
    out_path = os.path.join(HERE, "_daily_weather.csv")
    records = []
    offset = 1
    while True:
        resp = requests.get(
            "https://www.ncdc.noaa.gov/cdo-web/api/v2/data",
            headers={"token": NOAA_TOKEN},
            params={
                "datasetid": "GHCND", "stationid": STATION_ID,
                "startdate": start.isoformat(), "enddate": end.isoformat(),
                "units": "standard", "limit": 1000, "offset": offset,
                "datatypeid": list(DATATYPE_MAP.keys()),
            },
            timeout=60,
        )
        resp.raise_for_status()
        results = resp.json().get("results", [])
        if not results:
            break
        records.extend(results)
        offset += len(results)
        if len(results) < 1000:
            break
        time.sleep(0.3)

    by_date: dict = {}
    for rec in records:
        day = rec["date"][:10]
        col = DATATYPE_MAP.get(rec["datatype"])
        if col:
            by_date.setdefault(day, {})[col] = rec["value"]

    with open(out_path, "w", newline="", encoding="utf-8") as f:
        cols = ["date"] + list(DATATYPE_MAP.values())
        writer = csv.DictWriter(f, fieldnames=cols)
        writer.writeheader()
        for day in sorted(by_date):
            row = {"date": day}
            values = by_date[day]
            for col in DATATYPE_MAP.values():
                row[col] = (1 if col in values else 0) if col in FLAG_COLUMNS else values.get(col, "")
            writer.writerow(row)
    print(f"      {len(by_date):,} days")
    return out_path


def merge(complaints_path: str, weather_path: str) -> str:
    print("[3/6] Merging weather onto complaints...")
    import pandas as pd

    complaints = pd.read_csv(complaints_path)
    weather = pd.read_csv(weather_path)
    created = pd.to_datetime(complaints["created_date"], errors="coerce")
    closed = pd.to_datetime(complaints["closed_date"], errors="coerce")

    out = pd.DataFrame()
    out["Unique Key"] = complaints["unique_key"]
    out["Created Date"] = created.dt.strftime("%Y-%m-%d")
    out["Created_Time"] = created.dt.strftime("1900-01-01 %H:%M:%S")
    out["Closed Date"] = complaints["closed_date"]
    out["Agency"] = complaints["agency"]
    out["Agency Name"] = complaints["agency_name"]
    out["Complaint Type"] = complaints["complaint_type"]
    out["Problem Detail (formerly Descriptor)"] = complaints["descriptor"]
    out["Location Type"] = complaints["location_type"]
    out["Address Type"] = complaints["address_type"]
    out["Status"] = complaints["status"]
    out["Resolution Description"] = complaints["resolution_description"]
    out["Resolution Action Updated Date"] = complaints["resolution_action_updated_date"]
    out["Open Data Channel Type"] = complaints["open_data_channel_type"]
    out["Latitude"] = complaints["latitude"]
    out["Longitude"] = complaints["longitude"]
    fmt = "%-m/%-d/%Y" if os.name != "nt" else "%#m/%#d/%Y"
    out["date"] = created.dt.strftime(fmt)
    out["ClosedDate_Tableau"] = closed.dt.strftime("%Y-%m-%d")
    out["Created_Timestamp"] = created.dt.strftime("%Y-%m-%d %H:%M:%S")
    out["Borough"] = complaints["borough"]

    weather = weather.copy()
    weather["date"] = pd.to_datetime(weather["date"]).dt.strftime(fmt)

    merged = out.merge(weather, on="date", how="left")
    missing = merged["temp_avg"].isna().sum()
    if missing:
        print(f"      Warning: {missing:,} rows have no matching weather day.")

    out_path = os.path.join(HERE, "_daily_merged.csv")
    merged.to_csv(out_path, index=False)
    print(f"      {len(merged):,} rows")
    return out_path


def geo_enrich(merged_path: str) -> str:
    print("[4/6] Running geo-enrichment (NTA spatial join + major-area mapping)...")
    script_path = os.path.join(HERE, "geo_enrich_auto.py")
    if not os.path.exists(script_path):
        raise SystemExit(
            "scripts/geo_enrich_auto.py not found -- complete the one-time "
            "setup in SETUP_daily_update.md first (convert the notebook "
            "with nbconvert)."
        )
    out_path = os.path.join(HERE, "_daily_final.csv")
    subprocess.run([sys.executable, script_path, merged_path, out_path], check=True)
    print(f"      wrote {out_path}")
    return out_path


def load_to_postgres(conn, final_csv_path: str) -> int:
    print("[5/6] Loading into staging_311...")
    cur = conn.cursor()
    cur.execute(
        "SELECT column_name, is_generated FROM information_schema.columns "
        "WHERE table_name = 'staging_311' ORDER BY ordinal_position;"
    )
    table_columns = {row[0]: row[1] == "ALWAYS" for row in cur.fetchall()}
    insertable = {name for name, gen in table_columns.items() if not gen}

    with open(final_csv_path, "r", encoding="utf-8") as f:
        csv_header = next(csv.reader(f))
    csv_to_db = {c: normalize(c) for c in csv_header if normalize(c) in insertable}
    db_columns = list(csv_to_db.values())
    col_list = ", ".join(db_columns)

    cur.execute("CREATE TEMP TABLE staging_311_daily_load (LIKE staging_311 INCLUDING DEFAULTS) ON COMMIT DROP;")
    for col, is_generated in table_columns.items():
        if is_generated:
            cur.execute(f"ALTER TABLE staging_311_daily_load DROP COLUMN {col};")

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    with open(final_csv_path, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            writer.writerow([row[c] if row[c] != "" else r"\N" for c in csv_to_db])
    buffer.seek(0)
    cur.copy_expert(f"COPY staging_311_daily_load ({col_list}) FROM STDIN WITH (FORMAT csv, NULL '\\N')", buffer)

    cur.execute(
        f"INSERT INTO staging_311 ({col_list}) "
        f"SELECT {col_list} FROM staging_311_daily_load "
        f"ON CONFLICT (unique_key) DO NOTHING;"
    )
    inserted = cur.rowcount
    conn.commit()
    cur.close()
    print(f"      inserted {inserted:,} new rows")
    return inserted


def refresh_views(conn):
    print("[6/6] Refreshing materialized views + re-embedding new complaint types...")
    cur = conn.cursor()
    for view in MATERIALIZED_VIEWS_TO_REFRESH:
        cur.execute(f"REFRESH MATERIALIZED VIEW {view};")
        conn.commit()
        print(f"      refreshed {view}")
    cur.close()

    # Embed any newly-appeared distinct problem_detail values -- same
    # ON CONFLICT DO NOTHING pattern as embed_complaints.py, safe to run
    # every time even when there's nothing new to embed.
    from pgvector.psycopg2 import register_vector
    from sentence_transformers import SentenceTransformer

    register_vector(conn)
    cur = conn.cursor()
    cur.execute("""
        SELECT DISTINCT s.problem_detail FROM staging_311 s
        LEFT JOIN problem_detail_embeddings e ON s.problem_detail = e.problem_detail
        WHERE e.problem_detail IS NULL AND s.problem_detail IS NOT NULL;
    """)
    new_descriptions = [row[0] for row in cur.fetchall()]
    if new_descriptions:
        print(f"      embedding {len(new_descriptions)} new complaint descriptions...")
        model = SentenceTransformer("all-MiniLM-L6-v2")
        embeddings = model.encode(new_descriptions, show_progress_bar=False)
        for desc, vec in zip(new_descriptions, embeddings):
            cur.execute(
                "INSERT INTO problem_detail_embeddings (problem_detail, embedding) VALUES (%s, %s) "
                "ON CONFLICT (problem_detail) DO NOTHING;",
                (desc, vec),
            )
        conn.commit()
    else:
        print("      no new complaint descriptions to embed")
    cur.close()


def main():
    conn = psycopg2.connect(**DB_CONFIG)

    since = get_since_date(conn)
    until = date.today() - timedelta(days=SETTLE_LAG_DAYS)

    if since > until:
        print(f"Nothing to do -- newest data already loaded ({since - timedelta(days=1)}) "
              f"is within the {SETTLE_LAG_DAYS}-day settle lag of today.")
        conn.close()
        return

    print(f"Updating staging_311: {since} -> {until} "
          f"(holding back the last {SETTLE_LAG_DAYS} days until weather settles)\n")

    complaints_csv = pull_311(since, until)
    if not complaints_csv:
        print("No new 311 records in this range. Nothing to load.")
        conn.close()
        return

    weather_csv = pull_weather(since, until)
    merged_csv = merge(complaints_csv, weather_csv)
    final_csv = geo_enrich(merged_csv)
    inserted = load_to_postgres(conn, final_csv)

    if inserted:
        refresh_views(conn)
    else:
        print("[6/6] No new rows inserted, skipping view refresh / re-embed.")

    conn.close()

    for tmp in (complaints_csv, weather_csv, merged_csv, final_csv):
        try:
            os.remove(tmp)
        except OSError:
            pass

    print(f"\nDone. {inserted:,} new rows loaded, dashboard data now current through {until}.")
    print("Restart the bridge to see it reflected.")


if __name__ == "__main__":
    main()
