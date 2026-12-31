"""
scripts/export_static.py

Saves everything the dashboard needs as JSON files in dashboard/data/, so the
dashboard can run on GitHub Pages with no database, bridge or MCP server.
dashboard/static-api.js reads these files and answers the same requests the
bridge does.

Only totals and medians are exported, never individual complaints. The
database is opened read-only.

Run from the project folder, then commit dashboard/data/:
    python scripts/export_static.py

Connection settings come from PGPASSWORD, PGDATABASE, PGUSER, PGHOST and
PGPORT, the same as nyc311_mcp_server.py.
"""
import array
import base64
import getpass
import json
import os
from decimal import Decimal
from pathlib import Path

import psycopg2

OUT = Path(__file__).resolve().parent.parent / "dashboard" / "data"
VIEWS = [
    "kpi_summary", "borough_volume", "monthly_seasonal_trends", "day_night_distribution",
    "bottleneck_analysis", "area_locations", "area_agency_heatmap",
]
# Medians can't be combined across complaint types, so the Ask bar gets counts
# in narrow log-scale bins instead. 0.02 keeps the result within about 1%.
BIN = 0.02


class Index:
    """Gives each distinct value a number, so names are stored only once."""

    def __init__(self):
        self.values, self.lookup = [], {}

    def __call__(self, value):
        if value not in self.lookup:
            self.lookup[value] = len(self.values)
            self.values.append(value)
        return self.lookup[value]


def query(cur, sql):
    cur.execute(sql)
    return cur.fetchall()


def save(name, data):
    def default(v):
        if isinstance(v, Decimal):
            return str(v)  # the bridge sends decimals as strings too
        raise TypeError(type(v))

    path = OUT / name
    path.write_text(json.dumps(data, default=default, separators=(",", ":")), encoding="utf-8")
    print(f"  {name}: {path.stat().st_size / 1e6:.2f} MB")


def export_dashboard(cur, suffix, where):
    views = {}
    for view in VIEWS:
        rows = query(cur, f"SELECT * FROM {view}{suffix}")
        cols = [d[0] for d in cur.description]
        views[view] = [dict(zip(cols, r)) for r in rows]

    boroughs, areas, types, agencies = Index(), Index(), Index(), Index()
    cube = [
        [boroughs(b), areas(a), types(t), agencies(g), n]
        for b, a, t, g, n in query(cur, f"""
            SELECT borough, nyc_major_area, complaint_type, agency, COUNT(*)
            FROM staging_311 WHERE {where} GROUP BY 1, 2, 3, 4""")
    ]
    trends = [[m, types(t), n] for m, t, n in query(cur, f"""
        SELECT complaint_month, complaint_type, COUNT(*)
        FROM staging_311 WHERE {where} GROUP BY 1, 2""")]
    temps = {m: float(t) if t is not None else None for m, t in query(cur, f"""
        SELECT complaint_month, ROUND(AVG(temp_avg)::numeric, 1)
        FROM staging_311 WHERE {where} GROUP BY 1""")}
    # ignores the 2025 / Till Now toggle on purpose, like the MCP tool
    yearly = [list(r) for r in query(cur, """
        SELECT EXTRACT(YEAR FROM created_timestamp)::int,
               EXTRACT(MONTH FROM created_timestamp)::int, borough, COUNT(*)
        FROM staging_311 GROUP BY 1, 2, 3 ORDER BY 1, 2""")]
    return {
        "views": views, "boroughs": boroughs.values, "areas": areas.values,
        "types": types.values, "agencies": agencies.values,
        "cube": cube, "trends": trends, "temps": temps, "yearly": yearly,
    }


def export_ask(cur, where):
    boroughs, details = Index(), Index()
    vectors = array.array("f")
    for detail, text in query(cur, "SELECT problem_detail, embedding::text FROM problem_detail_embeddings ORDER BY 1"):
        details(detail)
        vectors.extend(json.loads(text))
    searchable = len(details.values)

    # problem_detail can be null, so those rows still count when the question
    # has no topic
    days = [[details(d), boroughs(b), dow, n] for d, b, dow, n in query(cur, f"""
        SELECT problem_detail, borough, EXTRACT(ISODOW FROM created_timestamp)::int, COUNT(*)
        FROM staging_311 WHERE {where} GROUP BY 1, 2, 3""")]
    hist = {}
    for d, b, k, n in query(cur, f"""
        SELECT problem_detail, borough,
               FLOOR(LN(GREATEST(resolution_time_hours, 0.001)) / {BIN})::int, COUNT(*)
        FROM staging_311
        WHERE resolution_time_hours IS NOT NULL AND {where}
        GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"""):
        hist.setdefault((details(d), boroughs(b)), []).extend([k, n])
    medians = [[b, float(m), n] for b, m, n in query(cur, f"""
        SELECT borough,
               ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY resolution_time_hours)::numeric, 2),
               COUNT(*)
        FROM staging_311
        WHERE resolution_time_hours IS NOT NULL AND {where}
        GROUP BY 1 ORDER BY 2""")]
    return {
        "details": details.values, "searchable": searchable, "boroughs": boroughs.values,
        "vectors": base64.b64encode(vectors.tobytes()).decode(), "days": days,
        "bin": BIN, "hist": [[d, b, bins] for (d, b), bins in hist.items()], "medians": medians,
    }


def main():
    conn = psycopg2.connect(
        dbname=os.environ.get("PGDATABASE", "nyc311"),
        user=os.environ.get("PGUSER", "postgres"),
        password=os.environ.get("PGPASSWORD") or getpass.getpass("Postgres password: "),
        host=os.environ.get("PGHOST", "localhost"),
        port=os.environ.get("PGPORT", "5432"),
    )
    conn.set_session(readonly=True)
    cur = conn.cursor()
    OUT.mkdir(exist_ok=True)

    print("Reading the database, this can take a few minutes...")
    total, first, last, total_2025 = query(cur, """
        SELECT COUNT(*), MIN(created_timestamp)::date, MAX(created_timestamp)::date,
               COUNT(*) FILTER (WHERE created_timestamp < '2026-01-01')
        FROM staging_311""")[0]
    same = total == total_2025  # nothing after 2025, so one set of files is enough

    scopes = [("all", "", "TRUE")]
    if not same:
        scopes.append(("2025", "_2025", "created_timestamp < '2026-01-01'"))
    for name, suffix, where in scopes:
        save(f"dashboard-{name}.json", export_dashboard(cur, suffix, where))
        save(f"ask-{name}.json", export_ask(cur, where))
    save("meta.json", {"total": total, "first": str(first), "last": str(last), "only2025": same})
    conn.close()
    print(f"Done: {total:,} complaints, {first} to {last}.")


if __name__ == "__main__":
    main()
