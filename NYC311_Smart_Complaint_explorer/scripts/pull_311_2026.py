"""
Pulls NYC 311 Service Request records from the Socrata Open Data API for a
date range not yet in your database -- by default, Jan 1 2026 through today,
i.e. the gap between your existing full-year-2025 dataset and now.

Why this is needed: your two existing files (311_weather_geo_Bor_3_7.csv and
_3_8.csv) both cover exactly 2025-01-01 through 2025-12-31 (verified by
scanning the Created Date column -- all 3,098,017 rows are dated 2025). To
build a "Till Now" dataset, you need the months since then, pulled fresh from
NYC Open Data, then run through the same weather-merge + geo-enrichment
pipeline you already have.

Dataset: NYC 311 Service Requests (2010-present), id erm2-nwe9
Docs:    https://dev.socrata.com/foundry/data.cityofnewyork.us/erm2-nwe9

Run with the project venv:
    C:\\pyenv\\nyc311\\Scripts\\python.exe scripts\\pull_311_2026.py

Output: raw_311_2026_gap.csv in the same folder, with column names matching
NYC Open Data's native field names (snake_case). The next script
(merge_311_weather_2026.py) renames/reshapes these to match what your
cleaning notebook expects.

Notes:
  - No API key is required for reasonable volumes, but Socrata will
    rate-limit anonymous requests. If you hit 429s, get a free app token at
    https://data.cityofnewyork.us/profile/app_tokens and set SOCRATA_APP_TOKEN
    below (or as an env var) -- it's free and just raises the rate limit.
  - Socrata caps a single request at 50,000 rows, so this pages through with
    $limit/$offset until a page comes back empty.
  - created_date in the source API is an ISO timestamp already, filtered
    with a plain $where clause -- no manual date parsing needed here.
"""

import os
import time
import csv
import sys
from datetime import date

import requests

# ---- Configuration -- edit these two dates to change the pull window ----
START_DATE = "2026-01-01T00:00:00"
END_DATE = date.today().isoformat() + "T23:59:59"  # today, inclusive

SOCRATA_DOMAIN = "data.cityofnewyork.us"
DATASET_ID = "erm2-nwe9"
APP_TOKEN = os.environ.get("SOCRATA_APP_TOKEN", "")  # optional but recommended

PAGE_SIZE = 50000
OUTPUT_PATH = os.path.join(os.path.dirname(__file__), "raw_311_2026_gap.csv")

# The columns your downstream pipeline actually uses (matches what shows up
# in your final cleaned CSVs, minus the fields added later by weather-merge
# and geo-enrichment). Trimming to just these keeps the pull faster and the
# file smaller -- add more here if you find you need another source column.
SELECT_COLUMNS = [
    "unique_key",
    "created_date",
    "closed_date",
    "agency",
    "agency_name",
    "complaint_type",
    "descriptor",
    "location_type",
    "address_type",
    "status",
    "resolution_description",
    "resolution_action_updated_date",
    "open_data_channel_type",
    "latitude",
    "longitude",
    "borough",
]


def fetch_page(offset: int) -> list[dict]:
    url = f"https://{SOCRATA_DOMAIN}/resource/{DATASET_ID}.json"
    params = {
        "$select": ",".join(SELECT_COLUMNS),
        "$where": f"created_date between '{START_DATE}' and '{END_DATE}'",
        "$order": "created_date",
        "$limit": PAGE_SIZE,
        "$offset": offset,
    }
    headers = {"X-App-Token": APP_TOKEN} if APP_TOKEN else {}
    resp = requests.get(url, params=params, headers=headers, timeout=60)
    resp.raise_for_status()
    return resp.json()


def main():
    print(f"Pulling NYC 311 records from {START_DATE} to {END_DATE}...")
    if not APP_TOKEN:
        print("No SOCRATA_APP_TOKEN set -- this will still work, just slower "
              "and more likely to hit rate limits on a big pull. See the "
              "module docstring for how to get a free token.")

    offset = 0
    total_rows = 0
    wrote_header = False

    with open(OUTPUT_PATH, "w", newline="", encoding="utf-8") as f:
        writer = None
        while True:
            page = fetch_page(offset)
            if not page:
                break

            if not wrote_header:
                writer = csv.DictWriter(f, fieldnames=SELECT_COLUMNS)
                writer.writeheader()
                wrote_header = True

            for row in page:
                writer.writerow({col: row.get(col, "") for col in SELECT_COLUMNS})

            total_rows += len(page)
            offset += PAGE_SIZE
            print(f"  ...{total_rows:,} rows so far (offset {offset:,})")
            time.sleep(0.2)  # be polite to the API

    if total_rows == 0:
        print("No rows returned -- double check START_DATE/END_DATE, or "
              "that there's actually new data past your existing 2025 file.")
        sys.exit(1)

    print(f"Done. Wrote {total_rows:,} rows to {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
