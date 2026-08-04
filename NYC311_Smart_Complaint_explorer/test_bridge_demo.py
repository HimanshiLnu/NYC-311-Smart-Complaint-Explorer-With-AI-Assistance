"""
test_bridge_demo.py

Quick sanity check for the backend. Hits the main endpoints on
nyc311_mcp_bridge.py and checks the response against numbers I already
confirmed by hand in psql, not just "did it return 200."

Start the bridge first:
    python -m uvicorn nyc311_mcp_bridge:app --host 127.0.0.1 --port 8000

Then run:
    python test_bridge_demo.py

Exits 0 if everything passes, 1 otherwise, and prints a log of each
request/response along the way.
"""
import json
import sys
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:8000"

# confirmed by hand against psql. these are 2025-only figures, so every
# check below explicitly requests dataset=2025 -- "all" now includes the
# 2026 gap load and won't match these anymore
EXPECTED_TOTAL_COMPLAINTS = 3_098_017
EXPECTED_HOTSPOT_AREA = "Northeast Bronx"

passed = 0
failed = 0


def get(path):
    url = f"{BASE}{path}"
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            body = resp.read().decode("utf-8")
            return resp.status, json.loads(body)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))
    except urllib.error.URLError as e:
        print(f"\n[FATAL] Could not reach {url}: {e}")
        print("Is the bridge running? Start it with:")
        print("  python -m uvicorn nyc311_mcp_bridge:app --host 127.0.0.1 --port 8000")
        sys.exit(1)


def check(label, condition, detail=""):
    global passed, failed
    status = "PASS" if condition else "FAIL"
    if condition:
        passed += 1
    else:
        failed += 1
    print(f"  [{status}] {label}{(' -- ' + detail) if detail and not condition else ''}")


def section(title):
    print(f"\n=== {title} ===")


def main():
    print(f"Target bridge: {BASE}")
    print("Reference values: 3,098,017 total complaints; hotspot = 'Northeast Bronx' (2025-only).\n")

    # --- 1. KPI summary (2025-only, so these numbers stay fixed) ---
    section("1. GET /api/dashboard/kpi_summary?dataset=2025  (tool: get_dashboard_data)")
    status, body = get("/api/dashboard/kpi_summary?dataset=2025")
    print(f"  HTTP {status}: {json.dumps(body)[:300]}")
    check("HTTP 200", status == 200)
    if status == 200 and isinstance(body, list) and body:
        row = body[0]
        check(
            "total_complaints == 3,098,017",
            row.get("total_complaints") == EXPECTED_TOTAL_COMPLAINTS,
            f"got {row.get('total_complaints')}",
        )
        check(
            "hotspot_area == 'Northeast Bronx'",
            row.get("hotspot_area") == EXPECTED_HOTSPOT_AREA,
            f"got {row.get('hotspot_area')}",
        )
    else:
        check("response is a non-empty list", False, f"got {type(body)}")

    # --- 2. Borough volume (2025-only -- "all" has a 6th "Unspecified"
    #     borough now from the 2026 gap load) ---
    section("2. GET /api/dashboard/borough_volume?dataset=2025  (tool: get_dashboard_data)")
    status, body = get("/api/dashboard/borough_volume?dataset=2025")
    print(f"  HTTP {status}: {json.dumps(body)[:300]}")
    check("HTTP 200", status == 200)
    check("returns 5 rows (one per borough)", isinstance(body, list) and len(body) == 5, f"got {len(body) if isinstance(body, list) else 'n/a'}")

    # --- 3. Top complaint types ---
    section("3. GET /api/top-complaints?n=5  (tool: get_top_complaint_types)")
    status, body = get("/api/top-complaints?n=5")
    print(f"  HTTP {status}: {json.dumps(body)[:300]}")
    check("HTTP 200", status == 200)
    check("returns exactly 5 rows", isinstance(body, list) and len(body) == 5, f"got {len(body) if isinstance(body, list) else 'n/a'}")

    # --- 4. Filtered stats (2025-only, so the upper-bound check below means
    #     something) ---
    section("4. GET /api/stats?borough=BROOKLYN&dataset=2025  (tool: get_complaint_stats)")
    status, body = get("/api/stats?borough=BROOKLYN&dataset=2025")
    print(f"  HTTP {status}: {json.dumps(body)[:300]}")
    check("HTTP 200", status == 200)
    check("response has a numeric 'count'", isinstance(body, dict) and isinstance(body.get("count"), int))
    check("count is a strict subset of total complaints", isinstance(body, dict) and 0 < body.get("count", 0) < EXPECTED_TOTAL_COMPLAINTS)

    # --- 5. Semantic search ---
    section("5. GET /api/search?query=loud+parties  (tool: search_complaints_by_meaning, SentenceTransformer + pgvector)")
    status, body = get("/api/search?query=loud+parties&limit=3")
    print(f"  HTTP {status}: {json.dumps(body)[:300]}")
    check("HTTP 200", status == 200)
    check(
        "matched_complaint_types is a non-empty list",
        isinstance(body, dict) and isinstance(body.get("matched_complaint_types"), list) and len(body["matched_complaint_types"]) > 0,
    )
    check(
        "counts_by_borough is a non-empty list",
        isinstance(body, dict) and isinstance(body.get("counts_by_borough"), list) and len(body["counts_by_borough"]) > 0,
    )

    # --- 6. Error handling ---
    # unrecognized view_name comes back as a normal 200 with an {"error"}
    # body instead of a 4xx, so check for that instead of a status code
    section("6. GET /api/dashboard/not_a_real_view  (error-handling path)")
    status, body = get("/api/dashboard/not_a_real_view")
    print(f"  HTTP {status}: {json.dumps(body)[:300]}")
    check(
        "invalid view name is rejected, not silently returning data",
        status == 200 and isinstance(body, list) and bool(body) and "error" in body[0],
        f"got HTTP {status}: {body}",
    )

    # --- Summary ---
    print(f"\n{'=' * 50}")
    print(f"RESULT: {passed} passed, {failed} failed")
    print("=" * 50)
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
