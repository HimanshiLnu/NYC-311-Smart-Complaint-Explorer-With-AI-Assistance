"""
nyc311_mcp_bridge.py

Translates the MCP server into plain HTTP so the browser dashboard can
call it (a browser can't speak MCP directly). Starts nyc311_mcp_server.py
as a background subprocess and exposes each of its 9 tools as a GET route
below -- each route calls exactly one tool, except /api/ask which is a
small router over three of them. Doesn't talk to Postgres directly, see
schema.sql for that.

Run with:
    uvicorn nyc311_mcp_bridge:app --reload
"""
import json
import os
import re
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER_SCRIPT = Path(__file__).parent / "nyc311_mcp_server.py"
# env is passed explicitly because the MCP client drops PGPASSWORD otherwise
server_params = StdioServerParameters(
    command=sys.executable, args=[str(SERVER_SCRIPT)], env=dict(os.environ)
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            app.state.session = session
            yield


app = FastAPI(title="nyc311 MCP Bridge", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)


async def call_tool(name: str, arguments: dict, list_result: bool = False):
    result = await app.state.session.call_tool(name, arguments)
    if result.isError:
        detail = result.content[0].text if result.content else f"{name} failed"
        raise HTTPException(status_code=502, detail=detail)
    if list_result:
        # list[dict]-returning tools get FastMCP structured output, wrapped
        # as {"result": [...]}
        return result.structuredContent["result"]
    # bare dict-returning tools don't get structured output, so parse the
    # JSON text content instead
    return json.loads(result.content[0].text)


@app.get("/api/dashboard/{view_name}")
async def dashboard(
    view_name: str,
    borough: Optional[str] = None,
    complaint_type: Optional[str] = None,
    dataset: str = "all",
):
    return await call_tool(
        "get_dashboard_data",
        {"view_name": view_name, "borough": borough, "complaint_type": complaint_type, "dataset": dataset},
        list_result=True,
    )


@app.get("/api/top-complaints")
async def top_complaints(n: int = 10, borough: Optional[str] = None, dataset: str = "all"):
    return await call_tool(
        "get_top_complaint_types", {"n": n, "borough": borough, "dataset": dataset}, list_result=True
    )


@app.get("/api/complaint-trends")
async def complaint_trends(
    top_n: int = 3, types: Optional[List[str]] = Query(None), dataset: str = "all"
):
    return await call_tool(
        "get_complaint_trends_by_type",
        {"top_n": top_n, "types": types, "dataset": dataset},
        list_result=True,
    )


@app.get("/api/area-complaint-types")
async def area_complaint_types(
    nyc_major_area: str,
    agency: Optional[str] = None,
    limit: int = 5,
    types: Optional[List[str]] = Query(None),
    dataset: str = "all",
):
    return await call_tool(
        "get_top_complaint_types_for_area",
        {"nyc_major_area": nyc_major_area, "agency": agency, "limit": limit, "types": types, "dataset": dataset},
        list_result=True,
    )


@app.get("/api/stats")
async def stats(
    borough: Optional[str] = None,
    major_area: Optional[str] = None,
    complaint_type: Optional[str] = None,
    dataset: str = "all",
):
    return await call_tool(
        "get_complaint_stats",
        {"borough": borough, "major_area": major_area, "complaint_type": complaint_type, "dataset": dataset},
    )


@app.get("/api/yearly-trends")
async def yearly_trends(boroughs: Optional[List[str]] = Query(None)):
    return await call_tool("get_yearly_monthly_trends", {"boroughs": boroughs}, list_result=True)


@app.get("/api/search")
async def search(query: str, limit: int = 5):
    return await call_tool("search_complaints_by_meaning", {"query": query, "limit": limit})


# simple regex-based intent detection for the Ask bar, no second model call
DAY_INTENT_RE = re.compile(r"\bday(s)?\b|weekday|weekend", re.IGNORECASE)
# checked before DAY_INTENT_RE since "how many days to resolve" would
# otherwise match "days" and get routed to the wrong branch
RESOLUTION_INTENT_RE = re.compile(
    r"how (fast|quickly|long)|resolution time|response time|\bresolve(d)?\b|\bresolving\b", re.IGNORECASE
)
# stems instead of full names so typos like "Manhatten" still match
BOROUGH_STEMS = {
    "BRONX": "bronx",
    "BROOKLYN": "brooklyn",
    "MANHATTAN": "manhat",
    "QUEENS": "queens",
    "STATEN ISLAND": "staten",
}
# question-structure words to strip before the semantic search, so a
# topic-less question doesn't get scoped to a random nearest-embedding
# match. "loud"/"loudest" etc are NOT in here since those are a real topic
GENERIC_STOPWORDS = {
    "how", "fast", "fastest", "quickly", "quick", "long", "day", "days",
    "which", "what", "when", "where", "who", "why", "is", "are", "do",
    "does", "did", "the", "a", "an", "in", "of", "for", "to", "on", "at",
    "about", "resolve", "resolved", "resolving", "resolution", "response",
    "time", "times", "complaint", "complaints", "most", "least", "top",
    "many", "borough", "boroughs", "area", "areas", "has", "have", "had",
}
BOROUGH_WORDS = {"bronx", "brooklyn", "manhattan", "manhatten", "queens", "staten", "island", "nyc"}


def detect_borough(text: str) -> Optional[str]:
    lowered = text.lower()
    for borough, stem in BOROUGH_STEMS.items():
        if stem in lowered:
            return borough
    return None


def detect_dataset(text: str) -> str:
    """Mirrors the dashboard's 2025 / Till Now toggle -- "2025" in the
    question scopes to calendar-year 2025, otherwise everything."""
    return "2025" if re.search(r"\b2025\b", text) else "all"


def extract_topic(question: str) -> str:
    """Strips filler/structure words and borough names, leaving whatever's
    left as the topic. Empty means the question has no real complaint
    topic (e.g. "how fast do complaints resolve in Manhattan"), so the
    caller should skip complaint-type scoping instead of matching on
    nothing."""
    words = re.findall(r"[a-zA-Z']+", question.lower())
    content = [w for w in words if w not in GENERIC_STOPWORDS and w not in BOROUGH_WORDS]
    return " ".join(content)


@app.get("/api/ask")
async def ask(question: str):
    borough = detect_borough(question)
    topic = extract_topic(question)
    dataset = detect_dataset(question)

    matched: list = []
    search_counts_by_borough: list = []
    if topic:
        # search on just the topic, not the whole question -- cleaner match
        search_result = await call_tool("search_complaints_by_meaning", {"query": topic, "limit": 5, "dataset": dataset})
        matched = search_result.get("matched_complaint_types") or []
        search_counts_by_borough = search_result.get("counts_by_borough") or []
        if not matched:
            answer = f'No matching complaints found for "{question}".'
            return {
                "question": question, "matched_complaint_types": [], "breakdown_type": "borough",
                "counts_by_borough": [], "answer": answer,
            }

    # None means "every complaint type" to the tools below
    types_arg = matched or None

    if RESOLUTION_INTENT_RE.search(question):
        # "how fast do complaints resolve" style question
        res_rows = await call_tool(
            "get_complaint_resolution_stats", {"types": types_arg, "dataset": dataset}, list_result=True
        )
        valid_rows = [r for r in res_rows if r["median_resolution_hours"] is not None]
        if borough:
            scoped = next((r for r in valid_rows if r["borough"] == borough), None)
            if scoped:
                answer = f"{borough.title()}: median resolution time is {scoped['median_resolution_hours']:.2f}h."
            else:
                answer = f"No resolution-time data found for {borough.title()}."
        elif valid_rows:
            fastest = min(valid_rows, key=lambda r: r["median_resolution_hours"])
            slowest = max(valid_rows, key=lambda r: r["median_resolution_hours"])
            answer = (
                f"Fastest: {fastest['borough'].title()} ({fastest['median_resolution_hours']:.2f}h). "
                f"Slowest: {slowest['borough'].title()} ({slowest['median_resolution_hours']:.2f}h)."
            )
        else:
            answer = "No resolution-time data found."
        return {
            "question": question, "matched_complaint_types": matched, "breakdown_type": "resolution_time",
            "resolution_by_borough": res_rows, "borough": borough, "answer": answer,
        }

    if DAY_INTENT_RE.search(question):
        # "which day is Manhattan loudest" style question
        day_rows = await call_tool(
            "get_complaint_day_pattern",
            {"types": types_arg, "borough": borough, "dataset": dataset},
            list_result=True,
        )
        borough_clause = f" in {borough.title()}" if borough else ""
        top_day = max(day_rows, key=lambda r: r["count"]) if day_rows else None
        if top_day and top_day["count"] > 0:
            answer = f"{top_day['day_of_week']} has the most{borough_clause} with {top_day['count']:,} complaints."
        else:
            answer = f"No day-of-week data found{borough_clause}."
        return {
            "question": question, "matched_complaint_types": matched, "breakdown_type": "day_of_week",
            "counts_by_day": day_rows, "borough": borough, "answer": answer,
        }

    # default: borough breakdown. reuse the semantic search counts if we
    # have a topic, otherwise just pull citywide volume
    if matched:
        counts_by_borough = search_counts_by_borough
    else:
        volume_rows = await call_tool(
            "get_dashboard_data",
            {"view_name": "borough_volume", "borough": None, "complaint_type": None, "dataset": dataset},
            list_result=True,
        )
        counts_by_borough = sorted(
            [{"borough": r["borough"], "count": r["total_complaints"]} for r in volume_rows],
            key=lambda r: r["count"], reverse=True,
        )
    if not counts_by_borough:
        answer = f'No matching complaints found for "{question}".'
    else:
        top = counts_by_borough[0]
        answer = f"{top['borough'].title()} has the most with {top['count']:,} complaints."
    return {
        "question": question, "matched_complaint_types": matched, "breakdown_type": "borough",
        "counts_by_borough": counts_by_borough, "answer": answer,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
