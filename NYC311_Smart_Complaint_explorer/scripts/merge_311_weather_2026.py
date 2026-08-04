"""
Merges raw_311_2026_gap.csv + raw_weather_2026_gap.csv into one CSV shaped
to match the column layout your cleaning notebook (311_data_cleaning-Copy2)
expects as input -- so the only change you need to make to run the notebook
on this new data is swapping the file path in its first cell.

How the target shape was determined: inspecting your existing cleaned
output files (311_weather_geo_Bor_3_7.csv / _3_8.csv) shows every column the
notebook's final_df ends up with. Backing out the notebook's own
transformations (it renames nta_borough -> Borough, adds nyc_major_area
from the geo join, and drops nta_name/geometry/index_right/match) gives the
column set below as what the *input* to the notebook must have looked like.
Two derived columns needed reconstructing from first principles:
  - Created Date in your final CSVs is date-only (e.g. "2025-11-15"), while
    Created_Timestamp carries the real full timestamp -- created_date is
    always midnight and created_timestamp is what actually has time-of-day.
    So here, Created Date is truncated to the date and Created_Timestamp
    keeps full precision.
  - Created_Time anchors the time-of-day onto a dummy 1900-01-01 date,
    matching the format already in your files (a common
    Tableau/Excel convention for "time of day, ignore the date part").

Run with the project venv, after both pull scripts have produced their
output files:
    C:\\pyenv\\nyc311\\Scripts\\python.exe scripts\\merge_311_weather_2026.py

Output: cleaned_input_2026_gap.csv -- point your notebook's first cell at
this file, run all cells, and you'll get a final_df covering the 2026 gap
with the same nyc_major_area / Borough reconciliation logic already applied
to your 2025 data.
"""

import os
import pandas as pd

HERE = os.path.dirname(__file__)
RAW_311_PATH = os.path.join(HERE, "raw_311_2026_gap.csv")
RAW_WEATHER_PATH = os.path.join(HERE, "raw_weather_2026_gap.csv")
OUTPUT_PATH = os.path.join(HERE, "cleaned_input_2026_gap.csv")


def main():
    print("Loading raw pulls...")
    complaints = pd.read_csv(RAW_311_PATH)
    weather = pd.read_csv(RAW_WEATHER_PATH)

    print(f"  {len(complaints):,} complaint rows, {len(weather):,} weather-days")

    # created_date from Socrata arrives as a full ISO timestamp string, e.g.
    # "2026-03-14T09:20:00.000". Parse once, then derive every date/time
    # variant your pipeline expects from that single parsed column.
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
    # Join key to weather, matching the M/D/YYYY format already in your files.
    out["date"] = created.dt.strftime("%-m/%-d/%Y") if os.name != "nt" else created.dt.strftime("%#m/%#d/%Y")
    out["ClosedDate_Tableau"] = closed.dt.strftime("%Y-%m-%d")
    out["Created_Timestamp"] = created.dt.strftime("%Y-%m-%d %H:%M:%S")
    out["Borough"] = complaints["borough"]

    # Weather needs the same join-key format to merge cleanly.
    weather = weather.copy()
    weather_date = pd.to_datetime(weather["date"])
    weather["date"] = (
        weather_date.dt.strftime("%-m/%-d/%Y") if os.name != "nt" else weather_date.dt.strftime("%#m/%#d/%Y")
    )

    print("Merging weather onto complaints by date...")
    merged = out.merge(weather, on="date", how="left")

    missing_weather = merged["temp_avg"].isna().sum()
    if missing_weather:
        print(f"  Warning: {missing_weather:,} rows have no matching weather day "
              f"-- check raw_weather_2026_gap.csv covers the full date range.")

    merged.to_csv(OUTPUT_PATH, index=False)
    print(f"Done. Wrote {len(merged):,} rows to {OUTPUT_PATH}")
    print("\nNext step: open 311_data_cleaning-Copy2.ipynb, change the file "
          "path in the first cell to this output file, and run all cells. "
          "That reuses your already-tested NTA shapefile join and major-area "
          "mapping dictionaries instead of reimplementing them here.")


if __name__ == "__main__":
    main()
