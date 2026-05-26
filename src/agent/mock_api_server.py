"""
CSC Calendar Mock API Server

Serves all CSC Calendar API endpoints using MySQL data.
Drop-in replacement for the real WB CSC API — just change API_GATEWAY_URL in .env.

Run:
    uv run src/agent/mock_api_server.py

Endpoints (same paths as real API, prefixed with /csc):
    GET  /csc/calendar-view        params: releaseDate, scrollPast, scrollFlag
    GET  /csc/title-view
    GET  /csc/event-data
    GET  /csc/user/profile
    GET  /csc/filter
    GET  /csc/search               params: q (query string)
    POST /csc/search               body: {query}
    GET  /csc/assumptions
    GET  /csc/title/details        params: titleId
    GET  /csc/audit                params: titleId
    GET  /csc/page/data
    GET  /health
"""

import os
from datetime import date, datetime, timedelta
from typing import Optional

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, Header, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

load_dotenv(override=True)

MOCK_DB_URL = os.getenv("MOCK_DB_URL", "mysql+pymysql://root:root@localhost:3306/csc_mock")
PORT        = int(os.getenv("MOCK_API_PORT", "8000"))

engine = create_engine(MOCK_DB_URL, pool_pre_ping=True, echo=False)
app    = FastAPI(title="CSC Calendar Mock API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _rows(sql: str, params: dict = None) -> list[dict]:
    with Session(engine) as session:
        result = session.execute(text(sql), params or {})
        cols = result.keys()
        return [dict(zip(cols, row)) for row in result.fetchall()]


def _fmt_date(d) -> Optional[str]:
    if d is None:
        return None
    if isinstance(d, (date, datetime)):
        return d.strftime("%b %d %Y")
    return str(d)


def _fmt_money(v) -> str:
    if v is None:
        return "$0"
    return f"${v/1_000_000:.2f} M"


def _title_to_dict(row: dict) -> dict:
    return {
        "titleId":       row["titleId"],
        "titleName":     row["titleName"],
        "distributor":   row["distributor"],
        "genre":         row["genre"],
        "releaseDate":   _fmt_date(row.get("releaseDate")),
        "theatricalDate":_fmt_date(row.get("theatricalDate")),
        "boxOffice":     _fmt_money(row.get("boxOffice")),
        "boxOfficeRaw":  row.get("boxOffice", 0),
        "windowDays":    row.get("windowDays", 90),
        "status":        row.get("status", "Confirmed"),
        "territory":     row.get("territory", "US"),
        "notes":         row.get("notes", ""),
    }


# ── Auth — accept any token (demo mode) ───────────────────────────────────────

def _check_auth(authorization: Optional[str]) -> None:
    pass  # Mock server accepts any token


# ── Endpoints ─────────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    return {"status": "ok", "server": "CSC Mock API", "version": "1.0.0"}


@app.get("/csc/calendar-view")
def calendar_view(
    releaseDate: Optional[str] = Query(None),
    scrollPast:  Optional[str] = Query(None),
    scrollFlag:  Optional[str] = Query(None),
    authorization: Optional[str] = Header(None),
):
    _check_auth(authorization)

    if releaseDate:
        try:
            ref = datetime.strptime(releaseDate, "%Y-%m-%d").date()
        except ValueError:
            ref = date.today()
    else:
        ref = date.today()

    include_past = scrollPast in ("1", "true", "True", True)

    if include_past:
        window_start = ref - timedelta(days=90)
        window_end   = ref + timedelta(days=90)
    else:
        window_start = ref
        window_end   = ref + timedelta(days=90)

    rows = _rows(
        "SELECT * FROM titles WHERE releaseDate BETWEEN :start AND :end ORDER BY releaseDate",
        {"start": window_start, "end": window_end},
    )
    return {
        "calendarDate": str(ref),
        "windowStart":  str(window_start),
        "windowEnd":    str(window_end),
        "totalTitles":  len(rows),
        "titles":       [_title_to_dict(r) for r in rows],
    }


@app.get("/csc/title-view")
def title_view(authorization: Optional[str] = Header(None)):
    _check_auth(authorization)
    rows = _rows("SELECT * FROM titles ORDER BY releaseDate")
    return {
        "totalTitles": len(rows),
        "titles": [_title_to_dict(r) for r in rows],
    }


@app.get("/csc/event-data")
def event_data(authorization: Optional[str] = Header(None)):
    _check_auth(authorization)
    rows = _rows("SELECT * FROM events ORDER BY eventDate")
    return {
        "totalEvents": len(rows),
        "events": [
            {
                "eventId":    r["eventId"],
                "titleId":    r["titleId"],
                "titleName":  r["titleName"],
                "eventType":  r["eventType"],
                "eventDate":  _fmt_date(r.get("eventDate")),
                "windowDays": r.get("windowDays", 0),
                "distributor":r.get("distributor", ""),
            }
            for r in rows
        ],
    }


@app.get("/csc/user/profile")
def user_profile(authorization: Optional[str] = Header(None)):
    _check_auth(authorization)
    rows = _rows("SELECT * FROM users LIMIT 1")
    if not rows:
        return {"userId": 1, "email": "demo@wbd.com", "name": "Demo User", "role": "Viewer"}
    r = rows[0]
    return {
        "userId":    r["userId"],
        "email":     r["email"],
        "name":      r["name"],
        "role":      r["role"],
        "territory": r.get("territory", "US"),
    }


@app.get("/csc/filter")
def get_filters(authorization: Optional[str] = Header(None)):
    _check_auth(authorization)
    rows = _rows("SELECT * FROM filters ORDER BY filterType, filterValue")
    result: dict = {}
    for r in rows:
        ftype = r["filterType"]
        if ftype not in result:
            result[ftype] = []
        result[ftype].append({"value": r["filterValue"], "label": r["displayName"]})
    return {"filters": result}


@app.get("/csc/search")
def search_get(
    q: Optional[str] = Query(None),
    distributor: Optional[str] = Query(None),
    genre: Optional[str] = Query(None),
    authorization: Optional[str] = Header(None),
):
    _check_auth(authorization)
    return _do_search(q, distributor, genre)


@app.post("/csc/search")
async def search_post(request: Request, authorization: Optional[str] = Header(None)):
    _check_auth(authorization)
    try:
        body = await request.json()
        q           = body.get("query") or body.get("q") or body.get("search")
        distributor = body.get("distributor")
        genre       = body.get("genre")
    except Exception:
        q = distributor = genre = None
    return _do_search(q, distributor, genre)


def _do_search(q: Optional[str], distributor: Optional[str], genre: Optional[str]) -> dict:
    conditions = ["1=1"]
    params: dict = {}
    if q:
        conditions.append("(titleName LIKE :q OR genre LIKE :q OR distributor LIKE :q)")
        params["q"] = f"%{q}%"
    if distributor:
        conditions.append("distributor = :dist")
        params["dist"] = distributor
    if genre:
        conditions.append("genre = :genre")
        params["genre"] = genre

    sql  = f"SELECT * FROM titles WHERE {' AND '.join(conditions)} ORDER BY releaseDate LIMIT 50"
    rows = _rows(sql, params)
    return {
        "query":        q or "",
        "totalResults": len(rows),
        "results":      [_title_to_dict(r) for r in rows],
    }


@app.get("/csc/assumptions")
def get_assumptions(authorization: Optional[str] = Header(None)):
    _check_auth(authorization)
    rows = _rows("SELECT * FROM assumptions ORDER BY category")
    return {
        "totalAssumptions": len(rows),
        "assumptions": [
            {
                "assumptionId": r["assumptionId"],
                "category":     r["category"],
                "description":  r["description"],
                "value":        r["value"],
                "updatedAt":    str(r.get("updatedAt", "")),
            }
            for r in rows
        ],
    }


@app.get("/csc/title/details")
def title_details(
    titleId: int = Query(...),
    authorization: Optional[str] = Header(None),
):
    _check_auth(authorization)
    rows = _rows("SELECT * FROM titles WHERE titleId = :id", {"id": titleId})
    if not rows:
        return {"error": f"Title {titleId} not found"}
    t = _title_to_dict(rows[0])

    # Add events for this title
    events = _rows("SELECT * FROM events WHERE titleId = :id ORDER BY eventDate", {"id": titleId})
    t["events"] = [
        {
            "eventType": e["eventType"],
            "eventDate": _fmt_date(e.get("eventDate")),
            "windowDays": e.get("windowDays", 0),
        }
        for e in events
    ]
    return t


@app.get("/csc/audit")
def get_audit(
    titleId: int = Query(...),
    authorization: Optional[str] = Header(None),
):
    _check_auth(authorization)
    rows = _rows("SELECT * FROM titles WHERE titleId = :id", {"id": titleId})
    if not rows:
        return {"error": f"Title {titleId} not found"}
    title = rows[0]
    return {
        "titleId":   titleId,
        "titleName": title["titleName"],
        "auditLog": [
            {
                "action":    "Created",
                "changedBy": "system",
                "timestamp": "2025-01-15T09:00:00Z",
                "changes":   {"status": {"from": None, "to": title["status"]}},
            },
            {
                "action":    "ReleaseDate Confirmed",
                "changedBy": "demo.user@wbd.com",
                "timestamp": "2025-06-01T14:30:00Z",
                "changes":   {"releaseDate": {"from": "TBD", "to": str(title.get("releaseDate", ""))}},
            },
        ],
    }


@app.get("/csc/page/data")
def page_data(authorization: Optional[str] = Header(None)):
    _check_auth(authorization)
    today = date.today()
    upcoming = _rows(
        "SELECT * FROM titles WHERE releaseDate >= :today ORDER BY releaseDate LIMIT 10",
        {"today": today},
    )
    recent = _rows(
        "SELECT * FROM titles WHERE releaseDate < :today ORDER BY releaseDate DESC LIMIT 10",
        {"today": today},
    )
    total = _rows("SELECT COUNT(*) as cnt FROM titles")[0]["cnt"]
    return {
        "pageTitle":      "CSC Calendar (Demo)",
        "totalTitles":    total,
        "upcomingTitles": [_title_to_dict(r) for r in upcoming],
        "recentTitles":   [_title_to_dict(r) for r in recent],
        "generatedAt":    datetime.now().isoformat(),
    }


# ── Run ───────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print(f"""
╔══════════════════════════════════════════════════════════╗
║          CSC Calendar Mock API Server                    ║
╠══════════════════════════════════════════════════════════╣
║  Running on: http://localhost:{PORT:<4}                      ║
║  DB        : {MOCK_DB_URL[:46]:<46} ║
║                                                          ║
║  To use:  set API_GATEWAY_URL=http://localhost:{PORT:<4}     ║
║  in your .env file                                       ║
╚══════════════════════════════════════════════════════════╝
""")
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="warning")
