"""
One-off: fetches Central Park weather for just 2026-07-22 through today,
the 2-day (now maybe 3-day) tail that raw_weather_2026_gap.csv was missing
because NOAA hadn't published it yet at the time of the original pull --
pull_weather_2026.py originally stopped at 2026-07-21.

Same station, same datatype mapping, same TAVG-missing fallback as
pull_weather_2026.py -- just a narrower date range and a separate output
file so it doesn't clobber the already-verified 202-day file.

Run with the project venv (NOAA_TOKEN required, same as pull_weather_2026.py):
    C:\\pyenv\\nyc311\\Scripts\\python.exe scripts\\pull_weather_2026_tail.py
"""

import os
import time
import csv
from datetime import date

import requests

NOAA_TOKEN = os.environ.get("NOAA_TOKEN", "")
STATION_ID = "GHCND:USW00094728"
START_DATE = "2026-07-22"
END_DATE = date.today().isoformat()

OUTPUT_PATH = os.path.join(os.path.dirname(__file__), "raw_weather_2026_tail.csv")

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


def fetch_all_records(start: str, end: str) -> list[dict]:
    records = []
    offset = 1
    while True:
        resp = requests.get(
            CDO_BASE,
            headers={"token": NOAA_TOKEN},
            params={
                "datasetid": "GHCND",
                "stationid": STATION_ID,
                "startdate": start,
                "enddate": end,
                "units": "standard",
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
        raise SystemExit("NOAA_TOKEN is not set.")

    print(f"Pulling Central Park weather from {START_DATE} to {END_DATE}...")
    all_records = fetch_all_records(START_DATE, END_DATE)

    by_date: dict[str, dict] = {}
    for rec in all_records:
        day = rec["date"][:10]
        col = DATATYPE_MAP.get(rec["datatype"])
        if not col:
            continue
        by_date.setdefault(day, {})[col] = rec["value"]

    if not by_date:
        print("No weather records returned yet for this range -- NOAA likely "
              "still hasn't published it. Nothing written.")
        return

    with open(OUTPUT_PATH, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=OUTPUT_COLUMNS)
        writer.writeheader()
        for day in sorted(by_date):
            row = {"date": day}
            values = by_date[day]
            for col in DATATYPE_MAP.values():
                if col in FLAG_COLUMNS:
                    row[col] = 1 if col in values else 0
                else:
                    row[col] = values.get(col, "")
            writer.writerow(row)

    print(f"Done. Wrote {len(by_date):,} days of weather to {OUTPUT_PATH}")
    print("Dates covered:", ", ".join(sorted(by_date)))


if __name__ == "__main__":
    main()
