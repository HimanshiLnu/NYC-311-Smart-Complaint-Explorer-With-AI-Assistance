"""
Pulls daily Central Park weather from NOAA's Climate Data Online (CDO) API,
station GHCND:USW00094728, for the same gap period as pull_311_2026.py
(Jan 1 2026 through today).

Why this station: the weather columns already in your cleaned CSVs (fog,
heavy_fog, thunder, hail, smoke_haze, wind_speed_2min, wind_speed_5sec,
temp_avg/max/min, avg_wind_speed, precipitation, snowfall) match NOAA's
GHCN-Daily field names exactly (WT01/WT02/WT03/WT05/WT08 weather-type flags,
WSF2/WSF5 wind gusts, TAVG/TMAX/TMIN, AWND, PRCP, SNOW) -- this is Central
Park's long-running station, the standard reference station for "NYC
weather," which is what your original data was already built on.

PREREQUISITE: NOAA CDO requires a free API token (unlike the Socrata 311
API, this one is not optional). Request one at:
    https://www.ncdc.noaa.gov/cdo-web/token
It arrives by email in a few minutes. Then either set it as an environment
variable before running:
    set NOAA_TOKEN=your_token_here          (Windows cmd)
    $env:NOAA_TOKEN="your_token_here"        (PowerShell)
or paste it directly into NOAA_TOKEN below.

Run with the project venv:
    C:\\pyenv\\nyc311\\Scripts\\python.exe scripts\\pull_weather_2026.py

Output: raw_weather_2026_gap.csv, one row per date, columns matching your
existing weather columns exactly.
"""

import os
import time
import csv
from datetime import date, timedelta

import requests

# ---- Configuration ----
NOAA_TOKEN = os.environ.get("NOAA_TOKEN", "")  # required -- see docstring
STATION_ID = "GHCND:USW00094728"  # Central Park, NY
START_DATE = "2026-01-01"
END_DATE = date.today().isoformat()

OUTPUT_PATH = os.path.join(os.path.dirname(__file__), "raw_weather_2026_gap.csv")

# NOAA datatype -> your column name
DATATYPE_MAP = {
    "AWND": "avg_wind_speed",
    "PRCP": "precipitation",
    "SNOW": "snowfall",
    "TAVG": "temp_avg",
    "TMAX": "temp_max",
    "TMIN": "temp_min",
    "WSF2": "wind_speed_2min",
    "WSF5": "wind_speed_5sec",
    "WT01": "fog",
    "WT02": "heavy_fog",
    "WT03": "thunder",
    "WT05": "hail",
    "WT08": "smoke_haze",
}
FLAG_COLUMNS = {"fog", "heavy_fog", "thunder", "hail", "smoke_haze"}
OUTPUT_COLUMNS = ["date"] + list(DATATYPE_MAP.values())

CDO_BASE = "https://www.ncdc.noaa.gov/cdo-web/api/v2/data"


def daterange_chunks(start: str, end: str, days: int = 300):
    """NOAA CDO caps a single request's date span at ~1 year; chunk to be safe."""
    start_d = date.fromisoformat(start)
    end_d = date.fromisoformat(end)
    cur = start_d
    while cur <= end_d:
        chunk_end = min(cur + timedelta(days=days), end_d)
        yield cur.isoformat(), chunk_end.isoformat()
        cur = chunk_end + timedelta(days=1)


def fetch_all_records(start: str, end: str) -> list[dict]:
    records = []
    offset = 1  # NOAA CDO offset is 1-indexed
    while True:
        resp = requests.get(
            CDO_BASE,
            headers={"token": NOAA_TOKEN},
            params={
                "datasetid": "GHCND",
                "stationid": STATION_ID,
                "startdate": start,
                "enddate": end,
                "units": "standard",  # Fahrenheit, mph, inches -- matches your existing values
                "limit": 1000,
                "offset": offset,
                "datatypeid": list(DATATYPE_MAP.keys()),
            },
            timeout=60,
        )
        resp.raise_for_status()
        body = resp.json()
        results = body.get("results", [])
        if not results:
            break
        records.extend(results)
        offset += len(results)
        if len(results) < 1000:
            break
        time.sleep(0.3)
    return records


def main():
    if not NOAA_TOKEN:
        raise SystemExit(
            "NOAA_TOKEN is not set. Get a free token at "
            "https://www.ncdc.noaa.gov/cdo-web/token and set it as an env "
            "var (see this script's docstring) before running."
        )

    print(f"Pulling Central Park weather from {START_DATE} to {END_DATE}...")

    all_records = []
    for chunk_start, chunk_end in daterange_chunks(START_DATE, END_DATE):
        print(f"  chunk {chunk_start} -> {chunk_end}")
        all_records.extend(fetch_all_records(chunk_start, chunk_end))

    # Pivot: one row per date, one column per datatype.
    by_date: dict[str, dict] = {}
    for rec in all_records:
        day = rec["date"][:10]  # "2026-03-14T00:00:00" -> "2026-03-14"
        col = DATATYPE_MAP.get(rec["datatype"])
        if not col:
            continue
        by_date.setdefault(day, {})[col] = rec["value"]

    if not by_date:
        raise SystemExit(
            "No weather records returned -- check the token, station ID, "
            "and date range."
        )

    with open(OUTPUT_PATH, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=OUTPUT_COLUMNS)
        writer.writeheader()
        for day in sorted(by_date):
            row = {"date": day}
            values = by_date[day]
            for col in DATATYPE_MAP.values():
                if col in FLAG_COLUMNS:
                    # Presence of a WT record for that day means it occurred;
                    # NOAA only returns a row when the flag is set, so a
                    # missing value here genuinely means "did not occur."
                    row[col] = 1 if col in values else 0
                else:
                    row[col] = values.get(col, "")
            writer.writerow(row)

    print(f"Done. Wrote {len(by_date):,} days of weather to {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
