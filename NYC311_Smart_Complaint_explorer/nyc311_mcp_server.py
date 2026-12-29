"""
nyc311_mcp_server.py

MCP tool server for the NYC 311 Smart Complaint Explorer project. All the
actual query logic lives here -- the REST bridge (nyc311_mcp_bridge.py) and
the dashboard both go through these same tools instead of duplicating SQL
in two places.

Data sources (nothing here is simulated):
- NYC 311 Service Requests, NYC Open Data / Socrata:
  https://data.cityofnewyork.us/Social-Services/311-Service-Requests-from-2010-to-Present/erm2-nwe9
- NOAA Climate Data Online, Central Park station GHCND:USW00094728:
  https://www.ncdc.noaa.gov/cdo-web/
Pulled and merged by the scripts in scripts/, see README.md.

Database: Postgres db "nyc311", needs the pgvector extension for the
nearest-neighbor search in search_complaints_by_meaning(). Full schema
with column comments is in schema.sql.

Main table is staging_311 (one row per complaint, joined with that day's
weather). Columns worth knowing about:
  unique_key             - request id, primary key
  created_timestamp      - use this for anything time-of-day related, NOT
                            created_date (created_date is always midnight)
  closed_date             - null if still open
  resolution_time_hours   - generated column, hours between the two above
  complaint_type / problem_detail - problem_detail is the finer-grained
                            one, and what semantic search actually matches on
  borough / nyc_major_area - assigned during cleaning via spatial join
  temp_avg, temp_max, temp_min, precipitation, snowfall, avg_wind_speed,
  fog, heavy_fog, thunder, hail, smoke_haze - same-day weather, Central Park
See schema.sql for the rest of the columns.
"""
import os
from functools import lru_cache
from typing import Optional
import psycopg2
from pgvector.psycopg2 import register_vector
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("nyc311")


# loaded on the first search, then reused. Not loaded at startup because the
# import and model download can outlast the MCP client's startup timeout
@lru_cache(maxsize=1)
def get_model():
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer("all-MiniLM-L6-v2")


def get_connection():
    conn = psycopg2.connect(
        dbname=os.environ.get("PGDATABASE", "nyc311"),
        user=os.environ.get("PGUSER", "postgres"),
        password=os.environ.get("PGPASSWORD"),
        host=os.environ.get("PGHOST", "localhost"),
        port=os.environ.get("PGPORT", "5432"),
    )
    register_vector(conn)
    return conn


# "all" = every row through today, "2025" = calendar year 2025 only.
# dashboard views use separate "<view>_2025" views for this instead of a
# live filter, since most of them are pre-aggregated and can't be scoped
# after the fact -- see scripts/create_2025_scoped_views.sql
DATASET_2025_CUTOFF = "2026-01-01"


def add_dataset_condition(dataset: str, conditions: list, params: list) -> None:
    """Appends a created_timestamp filter in place when dataset == '2025'."""
    if dataset == "2025":
        conditions.append("created_timestamp < %s")
        params.append(DATASET_2025_CUTOFF)


@mcp.tool()
def search_complaints_by_meaning(query: str, limit: int = 5, dataset: str = "all") -> dict:
    """
    Match a natural-language description to real NYC 311 complaint types
    and return counts by borough. Use for fuzzy stuff like "noise from
    parties" where the exact complaint_type isn't known.

    Args:
        query: natural-language description, e.g. "loud parties" or
            "broken street lights".
        limit: how many complaint types to match (default 5).
        dataset: "all" or "2025" -- only scopes the borough counts, not
            which types get matched (the embeddings table has no per-row
            date to filter on).
    """
    query_vec = get_model().encode(query)
    conn = get_connection()
    cur = conn.cursor()

    cur.execute(
        """
        SELECT problem_detail
        FROM problem_detail_embeddings
        ORDER BY embedding <-> %s
        LIMIT %s;
        """,
        (query_vec, limit),
    )
    matched_types = [row[0] for row in cur.fetchall()]

    conditions = ["problem_detail = ANY(%s)"]
    params: list = [matched_types]
    add_dataset_condition(dataset, conditions, params)
    where_clause = "WHERE " + " AND ".join(conditions)

    cur.execute(
        f"""
        SELECT borough, COUNT(*) AS complaint_count
        FROM staging_311
        {where_clause}
        GROUP BY borough
        ORDER BY complaint_count DESC;
        """,
        tuple(params),
    )
    counts_by_borough = [{"borough": row[0], "count": row[1]} for row in cur.fetchall()]

    cur.close()
    conn.close()
    return {"matched_complaint_types": matched_types, "counts_by_borough": counts_by_borough}


@mcp.tool()
def get_complaint_stats(
    borough: Optional[str] = None,
    major_area: Optional[str] = None,
    complaint_type: Optional[str] = None,
    dataset: str = "all",
) -> dict:
    """
    Exact complaint count, optionally filtered by borough, major area, or
    complaint type. Blank filters match everything. Use this when the
    exact complaint_type is already known.

    Args:
        borough: e.g. "BROOKLYN", "BRONX", "MANHATTAN", "QUEENS", "STATEN ISLAND".
        major_area: e.g. "Northeast Bronx", "Flatbush".
        complaint_type: exact value, e.g. "Noise - Residential".
        dataset: "all" or "2025".
    """
    conn = get_connection()
    cur = conn.cursor()

    conditions = []
    params: list = []
    if borough:
        conditions.append("borough = %s")
        params.append(borough.upper())
    if major_area:
        conditions.append("nyc_major_area = %s")
        params.append(major_area)
    if complaint_type:
        conditions.append("complaint_type = %s")
        params.append(complaint_type)
    add_dataset_condition(dataset, conditions, params)

    where_clause = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    cur.execute(f"SELECT COUNT(*) FROM staging_311 {where_clause};", params)
    count = cur.fetchone()[0]

    cur.close()
    conn.close()
    return {
        "filters": {"borough": borough, "major_area": major_area, "complaint_type": complaint_type, "dataset": dataset},
        "count": count,
    }


# only these views can be queried by name -- keeps get_dashboard_data from
# opening up arbitrary SQL execution to a plain string argument
ALLOWED_DASHBOARD_VIEWS = {
    "kpi_summary",
    "borough_volume",
    "monthly_seasonal_trends",
    "complaint_vs_temperature",
    "complaint_vs_temperature_by_type",
    "day_night_distribution",
    "bottleneck_analysis",
    "area_agency_heatmap",
    "service_performance_summary",
    "area_locations",
}


@mcp.tool()
def get_dashboard_data(
    view_name: str,
    borough: Optional[str] = None,
    complaint_type: Optional[str] = None,
    dataset: str = "all",
) -> list[dict]:
    """
    Fetch rows from one of the pre-built dashboard views, optionally
    filtered to a borough and/or complaint type -- only applies if that
    view actually has the matching column, so this never errors on a view
    that doesn't support the filter.

    Args:
        view_name: One of: kpi_summary, borough_volume,
            monthly_seasonal_trends, complaint_vs_temperature,
            complaint_vs_temperature_by_type, day_night_distribution,
            bottleneck_analysis, area_agency_heatmap,
            service_performance_summary, area_locations.
        borough: optional, e.g. "BROOKLYN". Only applies to views with a
            borough column.
        complaint_type: optional exact type. Only applies to views with a
            complaint_type column.
        dataset: "all" or "2025" -- "2025" hits a separate "<view_name>_2025"
            view instead of filtering this one, since most of these are
            pre-aggregated and can't be scoped after the fact.
    """
    if view_name not in ALLOWED_DASHBOARD_VIEWS:
        return [{"error": f"'{view_name}' is not a recognized dashboard view.",
                  "allowed_views": sorted(ALLOWED_DASHBOARD_VIEWS)}]
    if dataset not in ("all", "2025"):
        return [{"error": f"'{dataset}' is not a recognized dataset. Use 'all' or '2025'."}]

    actual_view = f"{view_name}_2025" if dataset == "2025" else view_name

    conn = get_connection()
    cur = conn.cursor()
    # safe to interpolate view_name/actual_view here since it was already
    # checked against the allowlist above -- don't do this with raw input
    try:
        # 0-row query just to read cur.description for the real columns,
        # so a filter only applies to views that can actually support it
        cur.execute(f"SELECT * FROM {actual_view} LIMIT 0;")
    except psycopg2.errors.UndefinedTable:
        conn.rollback()
        cur.close()
        conn.close()
        return [{"error": f"'{actual_view}' does not exist yet -- run "
                           f"scripts/create_2025_scoped_views.sql first.",
                  "view": actual_view}]
    available_columns = {desc[0] for desc in cur.description}

    conditions = []
    params: list = []
    if borough and "borough" in available_columns:
        conditions.append("borough = %s")
        params.append(borough.upper())
    if complaint_type and "complaint_type" in available_columns:
        conditions.append("complaint_type = %s")
        params.append(complaint_type)
    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    cur.execute(f"SELECT * FROM {actual_view} {where_clause};", params)
    columns = [desc[0] for desc in cur.description]
    rows = [dict(zip(columns, row)) for row in cur.fetchall()]

    cur.close()
    conn.close()
    return rows


@mcp.tool()
def get_top_complaint_types(n: int = 10, borough: Optional[str] = None, dataset: str = "all") -> list[dict]:
    """
    Top N complaint types by total volume, optionally scoped to one
    borough. Backs the dashboard's dynamic Top N complaint types card.

    Args:
        n: how many to return (default 10).
        borough: optional, e.g. "BROOKLYN". Leave blank for citywide.
        dataset: "all" or "2025".
    """
    conn = get_connection()
    cur = conn.cursor()

    conditions = []
    params: list = []
    if borough:
        conditions.append("borough = %s")
        params.append(borough.upper())
    add_dataset_condition(dataset, conditions, params)
    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    cur.execute(
        f"""
        SELECT complaint_type, COUNT(*) AS total_complaints
        FROM staging_311
        {where_clause}
        GROUP BY complaint_type
        ORDER BY total_complaints DESC
        LIMIT %s;
        """,
        (*params, n),
    )
    results = [{"complaint_type": row[0], "total_complaints": row[1]} for row in cur.fetchall()]

    cur.close()
    conn.close()
    return results


@mcp.tool()
def get_complaint_trends_by_type(
    top_n: int = 3, types: Optional[list[str]] = None, dataset: str = "all"
) -> list[dict]:
    """
    Monthly complaint counts for a set of complaint types, alongside that
    month's average temperature -- for the Complaint Trends vs.
    Temperature card. Unlike complaint_vs_temperature_by_type (fixed two
    columns), this returns one row per (month, complaint_type) so the
    frontend can stack however many series it needs against one shared
    temperature line. avg_monthly_temp is a citywide value, the same for
    every complaint_type in a given month.

    Args:
        top_n: how many top types to include by volume. Ignored if types
            is given.
        types: explicit list of types to use instead of ranking by volume,
            e.g. when the dashboard's checkbox filter has something
            selected. Wins over top_n whenever it's non-empty.
        dataset: "all" or "2025".
    """
    conn = get_connection()
    cur = conn.cursor()

    conditions = []
    params: list = []
    add_dataset_condition(dataset, conditions, params)
    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    if types:
        # explicit selection wins over the volume ranking below
        top_types = types
    else:
        # rank complaint types by volume within the same dataset scope
        cur.execute(
            f"""
            SELECT complaint_type
            FROM staging_311
            {where_clause}
            GROUP BY complaint_type
            ORDER BY COUNT(*) DESC
            LIMIT %s;
            """,
            (*params, top_n),
        )
        top_types = [row[0] for row in cur.fetchall()]
    if not top_types:
        cur.close()
        conn.close()
        return []

    # citywide avg temp per month, same for every type
    cur.execute(
        f"""
        SELECT complaint_month, ROUND(AVG(temp_avg)::numeric, 1) AS avg_monthly_temp
        FROM staging_311
        {where_clause}
        GROUP BY complaint_month
        ORDER BY complaint_month;
        """,
        tuple(params),
    )
    temp_by_month = {row[0]: (float(row[1]) if row[1] is not None else None) for row in cur.fetchall()}

    # monthly count per top-N complaint type
    type_conditions = conditions + ["complaint_type = ANY(%s)"]
    type_params = params + [top_types]
    type_where = "WHERE " + " AND ".join(type_conditions)
    cur.execute(
        f"""
        SELECT complaint_month, complaint_type, COUNT(*) AS complaint_count
        FROM staging_311
        {type_where}
        GROUP BY complaint_month, complaint_type
        ORDER BY complaint_month;
        """,
        tuple(type_params),
    )
    results = [
        {
            "complaint_month": row[0],
            "complaint_type": row[1],
            "complaint_count": row[2],
            "avg_monthly_temp": temp_by_month.get(row[0]),
        }
        for row in cur.fetchall()
    ]

    cur.close()
    conn.close()
    return results


@mcp.tool()
def get_top_complaint_types_for_area(
    nyc_major_area: str,
    agency: Optional[str] = None,
    limit: int = 5,
    types: Optional[list[str]] = None,
    dataset: str = "all",
) -> list[dict]:
    """
    Complaint-type counts for one specific NYC major area, optionally
    narrowed to a single agency. Used after clicking a cell in the area x
    agency heatmap (which only has a total count per cell) to break that
    total down by complaint type.

    Args:
        nyc_major_area: exact name, e.g. "Northeast Bronx".
        agency: optional exact agency code, e.g. "NYPD". Leave blank for
            every agency active in that area.
        limit: how many types to return by volume (default 5). Ignored if
            types is given.
        types: explicit list of types to restrict to instead of ranking by
            volume. Wins over limit whenever it's non-empty.
        dataset: "all" or "2025".
    """
    conn = get_connection()
    cur = conn.cursor()

    conditions = ["nyc_major_area = %s"]
    params: list = [nyc_major_area]
    if agency:
        conditions.append("agency = %s")
        params.append(agency)
    if types:
        conditions.append("complaint_type = ANY(%s)")
        params.append(types)
    add_dataset_condition(dataset, conditions, params)
    where_clause = "WHERE " + " AND ".join(conditions)

    if types:
        cur.execute(
            f"""
            SELECT complaint_type, COUNT(*) AS total_complaints
            FROM staging_311
            {where_clause}
            GROUP BY complaint_type
            ORDER BY total_complaints DESC;
            """,
            tuple(params),
        )
    else:
        cur.execute(
            f"""
            SELECT complaint_type, COUNT(*) AS total_complaints
            FROM staging_311
            {where_clause}
            GROUP BY complaint_type
            ORDER BY total_complaints DESC
            LIMIT %s;
            """,
            (*params, limit),
        )
    results = [{"complaint_type": row[0], "total_complaints": row[1]} for row in cur.fetchall()]

    cur.close()
    conn.close()
    return results


@mcp.tool()
def get_complaint_day_pattern(
    types: Optional[list[str]] = None,
    borough: Optional[str] = None,
    dataset: str = "all",
) -> list[dict]:
    """
    Complaint counts by day of week (Monday-Sunday) for a set of
    problem_detail values -- the fine-grained field search_complaints_by_meaning
    actually matches on, even though that tool calls the field
    matched_complaint_types. Pass that list straight in here to find which
    day those matches happen most. Always returns all 7 days (0 if none),
    Monday first, so a caller can chart it directly.

    Args:
        types: problem_detail values, e.g. matched_complaint_types from
            search_complaints_by_meaning. Leave blank for every complaint.
        borough: optional, e.g. "MANHATTAN". Leave blank for every borough.
        dataset: "all" or "2025".
    """
    conn = get_connection()
    cur = conn.cursor()

    conditions = []
    params: list = []
    if types:
        conditions.append("problem_detail = ANY(%s)")
        params.append(types)
    if borough:
        conditions.append("borough = %s")
        params.append(borough.upper())
    add_dataset_condition(dataset, conditions, params)
    where_clause = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    # ISODOW: 1=Monday .. 7=Sunday. created_timestamp, not created_date
    # (created_date is always midnight)
    cur.execute(
        f"""
        SELECT EXTRACT(ISODOW FROM created_timestamp)::int AS iso_dow, COUNT(*) AS complaint_count
        FROM staging_311
        {where_clause}
        GROUP BY 1;
        """,
        tuple(params),
    )
    counts = {row[0]: row[1] for row in cur.fetchall()}

    cur.close()
    conn.close()

    day_names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    return [{"day_of_week": day_names[i], "count": counts.get(i + 1, 0)} for i in range(7)]


@mcp.tool()
def get_complaint_resolution_stats(types: Optional[list[str]] = None, dataset: str = "all") -> list[dict]:
    """
    Median resolution time (hours) for a set of problem_detail values, by
    borough, fastest to slowest. Only counts complaints that have actually
    closed -- an open complaint has no resolution time yet.

    Args:
        types: problem_detail values, e.g. matched_complaint_types from
            search_complaints_by_meaning. Leave blank for every complaint.
        dataset: "all" or "2025".
    """
    conn = get_connection()
    cur = conn.cursor()

    conditions = ["resolution_time_hours IS NOT NULL"]
    params: list = []
    if types:
        conditions.append("problem_detail = ANY(%s)")
        params.append(types)
    add_dataset_condition(dataset, conditions, params)
    where_clause = "WHERE " + " AND ".join(conditions)

    cur.execute(
        f"""
        SELECT
            borough,
            ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY resolution_time_hours)::numeric, 2) AS median_resolution_hours,
            COUNT(*) AS complaint_count
        FROM staging_311
        {where_clause}
        GROUP BY borough
        ORDER BY median_resolution_hours ASC;
        """,
        tuple(params),
    )
    results = [
        {
            "borough": row[0],
            "median_resolution_hours": float(row[1]) if row[1] is not None else None,
            "count": row[2],
        }
        for row in cur.fetchall()
    ]

    cur.close()
    conn.close()
    return results


@mcp.tool()
def get_yearly_monthly_trends(boroughs: Optional[list[str]] = None) -> list[dict]:
    """
    Complaint volume by year and month, across every year in staging_311
    (e.g. Jan 2025 vs Jan 2026). For year-over-year comparisons -- the
    dashboard's dataset toggle can't do this since it picks one year in or
    out, not a side-by-side comparison. Always covers every year on
    purpose, ignoring the 2025/Till Now toggle.

    Args:
        boroughs: optional list, e.g. ["BROOKLYN", "QUEENS"] -- matches
            any of them (years are the series here, not boroughs). Leave
            blank for every borough.
    """
    conn = get_connection()
    cur = conn.cursor()

    conditions = []
    params: list = []
    if boroughs:
        conditions.append("borough = ANY(%s)")
        params.append([b.upper() for b in boroughs])
    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    cur.execute(
        f"""
        SELECT
            EXTRACT(YEAR FROM created_timestamp)::int AS year,
            EXTRACT(MONTH FROM created_timestamp)::int AS month,
            COUNT(*) AS complaint_count
        FROM staging_311
        {where_clause}
        GROUP BY 1, 2
        ORDER BY 1, 2;
        """,
        params,
    )
    results = [{"year": row[0], "month": row[1], "complaint_count": row[2]} for row in cur.fetchall()]

    cur.close()
    conn.close()
    return results


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
