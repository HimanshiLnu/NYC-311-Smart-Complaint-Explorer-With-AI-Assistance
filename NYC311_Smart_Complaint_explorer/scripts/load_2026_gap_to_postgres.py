"""
Appends the cleaned 2026-gap CSV (the output of your notebook, run against
merge_311_weather_2026.py's output) into the existing staging_311 table.

Rather than assuming exact column names match, this introspects the real
table schema first via information_schema and matches by a normalized
(lowercased, underscored) name -- the same "check what's actually there
before touching it" approach already used in get_dashboard_data(). Any CSV
column that can't be matched to a real table column is reported and
skipped, rather than silently guessing, and any table column marked
GENERATED (like resolution_time_hours) is automatically excluded since
Postgres computes those itself and will error if you try to insert into
them directly.

Safety: uses ON CONFLICT (unique_key) DO NOTHING, so re-running this after
a partial or repeated load won't create duplicate rows -- unique_key is
already staging_311's primary key (see schema.sql).

Run with the project venv, after you've run the notebook on
cleaned_input_2026_gap.csv and saved its final_df:
    C:\\pyenv\\nyc311\\Scripts\\python.exe scripts\\load_2026_gap_to_postgres.py

Edit FINAL_CSV_PATH below to point at wherever your notebook saved its
final_df.to_csv(...) output for the 2026 gap (mirroring how the notebook's
own last cell names its 2025 output, e.g. something like
311_weather_geo_Bor_2026_gap.csv).
"""

import csv
import io
import os
import re

import psycopg2

# ---- Configuration ----
FINAL_CSV_PATH = r"C:\Himanshi\Documents\Yeshiva University\Courses\Modern Intelligent Database System\Project\311_weather_geo_Bor_2026_gap.csv"

DB_CONFIG = dict(dbname="nyc311", user="postgres", password=" ", host="localhost", port=5432)


# A few CSV headers are legacy/Tableau-style names that don't reduce to
# their real staging_311 column via plain normalization -- e.g. "Problem
# Detail (formerly Descriptor)" normalizes to
# "problem_detail_formerly_descriptor", not "problem_detail". Without this
# override, that column (used by search_complaints_by_meaning's embeddings)
# would silently be dropped and left NULL for every 2026 row.
COLUMN_OVERRIDES = {
    "Problem Detail (formerly Descriptor)": "problem_detail",
}


def normalize(name: str) -> str:
    """'Problem Detail (formerly Descriptor)' -> 'problem_detail_formerly_descriptor'"""
    if name in COLUMN_OVERRIDES:
        return COLUMN_OVERRIDES[name]
    name = re.sub(r"[^\w\s]", "", name)  # drop punctuation like ( )
    name = name.strip().lower().replace(" ", "_")
    name = re.sub(r"_+", "_", name)
    return name


def main():
    if not os.path.exists(FINAL_CSV_PATH):
        raise SystemExit(
            f"{FINAL_CSV_PATH} not found -- edit FINAL_CSV_PATH at the top "
            f"of this script to point at your notebook's saved output for "
            f"the 2026 gap."
        )

    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()

    # 1. Get the real table schema: column name, whether it's a generated
    #    column (which we must never try to insert into), and its data type
    #    (needed below to fix up integer columns that pandas wrote as
    #    floats, e.g. "1.0" instead of "1").
    cur.execute(
        """
        SELECT column_name, is_generated, data_type
        FROM information_schema.columns
        WHERE table_name = 'staging_311'
        ORDER BY ordinal_position;
        """
    )
    rows = cur.fetchall()
    table_columns = {row[0]: row[1] == "ALWAYS" for row in rows}
    column_types = {row[0]: row[2] for row in rows}
    if not table_columns:
        raise SystemExit("staging_311 has no columns per information_schema -- "
                          "check DB_CONFIG points at the right database.")

    insertable_columns = {name for name, is_generated in table_columns.items() if not is_generated}
    integer_columns = {name for name, dtype in column_types.items() if dtype in ("smallint", "integer", "bigint")}

    # 2. Read the CSV header and match each column to a real table column
    #    by normalized name.
    with open(FINAL_CSV_PATH, "r", encoding="utf-8") as f:
        reader = csv.reader(f)
        csv_header = next(reader)

    csv_to_db = {}
    unmatched = []
    for csv_col in csv_header:
        norm = normalize(csv_col)
        if norm in insertable_columns:
            csv_to_db[csv_col] = norm
        else:
            unmatched.append(csv_col)

    if unmatched:
        print("These CSV columns didn't match any insertable staging_311 "
              "column and will be skipped:")
        for col in unmatched:
            print(f"  - {col!r} (normalized: {normalize(col)!r})")
        print("If any of these should map to a real column, check the "
              "normalize() function above or your table's actual column "
              "names via information_schema, and adjust.\n")

    if not csv_to_db:
        raise SystemExit("No CSV columns matched -- nothing to load. Check "
                          "the CSV really is the notebook's final_df output.")

    db_columns = list(csv_to_db.values())
    print(f"Loading columns: {db_columns}")

    # 3. Bulk load via COPY, staged through a temp table so ON CONFLICT can
    #    de-duplicate against rows already in staging_311 (e.g. if this
    #    script is accidentally run twice).
    cur.execute(
        f"CREATE TEMP TABLE staging_311_gap_load (LIKE staging_311 INCLUDING DEFAULTS) ON COMMIT DROP;"
    )
    # Generated columns can't be targeted by COPY into the temp table either
    # (it inherits the same GENERATED definition) -- drop them there too.
    for col, is_generated in table_columns.items():
        if is_generated:
            cur.execute(f"ALTER TABLE staging_311_gap_load DROP COLUMN {col};")

    col_list = ", ".join(db_columns)

    # Stream the matched columns (in DB-column order) into a temp file on
    # disk rather than an in-memory StringIO -- for a ~1.6GB source CSV with
    # verbose free-text fields (Resolution Description), buffering the
    # entire rewritten CSV in memory at once was hitting a MemoryError.
    # copy_expert just needs a file-like object to read() from, so a file
    # handle opened in text mode works the same way a StringIO did.
    import tempfile

    def coerce(value: str, db_col: str) -> str:
        if value == "":
            return r"\N"
        # pandas upcasts an int column to float64 the moment any value in it
        # is missing (even in a totally different column of the same
        # DataFrame's dtype-inference pass), which turns clean "1"/"0" flags
        # into "1.0"/"0.0" on write -- Postgres's COPY parser rejects a
        # decimal point for smallint/integer/bigint columns outright, so
        # strip it back to a real integer literal for those columns only.
        if db_col in integer_columns and "." in value:
            return str(int(float(value)))
        return value

    with tempfile.TemporaryFile(mode="w+", newline="", encoding="utf-8") as buffer:
        writer = csv.writer(buffer)
        with open(FINAL_CSV_PATH, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                writer.writerow([coerce(row[csv_col], db_col) for csv_col, db_col in csv_to_db.items()])
        buffer.seek(0)

        copy_sql = f"COPY staging_311_gap_load ({col_list}) FROM STDIN WITH (FORMAT csv, NULL '\\N')"
        cur.copy_expert(copy_sql, buffer)

    cur.execute("SELECT COUNT(*) FROM staging_311_gap_load;")
    staged_count = cur.fetchone()[0]
    print(f"Staged {staged_count:,} rows, inserting into staging_311 (skipping any duplicate unique_key)...")

    cur.execute(
        f"""
        INSERT INTO staging_311 ({col_list})
        SELECT {col_list} FROM staging_311_gap_load
        ON CONFLICT (unique_key) DO NOTHING;
        """
    )
    inserted = cur.rowcount
    conn.commit()

    cur.close()
    conn.close()

    print(f"Done. Inserted {inserted:,} new rows into staging_311 "
          f"({staged_count - inserted:,} were already present and skipped).")
    print("\nNext steps:")
    print("  1. Run embed_complaints.py again -- it only embeds NEW distinct")
    print("     problem_detail values (ON CONFLICT DO NOTHING), so this is safe.")
    print("  2. Run scripts/create_2025_scoped_views.sql if you haven't yet.")
    print("  3. Restart the bridge so it picks up the new row count.")


if __name__ == "__main__":
    main()
