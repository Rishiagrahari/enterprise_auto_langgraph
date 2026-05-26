"""
Domain-specific analysis tools for the Agentic CSC Calendar Agent.

These tools operate on data already fetched from the API.
They do NOT call the API themselves — they analyse the data in memory.

Tools:
  detect_date_conflicts   — find titles/events with overlapping dates
  prioritize_events       — rank upcoming events by urgency + business weight
  detect_changes          — diff current API data vs. LTM snapshot
  analyze_trends          — spot patterns across titles (genre, distributor, windows)
  generate_roadmap        — produce a week-by-week preparation timeline
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any


# ── Helpers ───────────────────────────────────────────────────────────────────

def _parse_date(val: Any) -> date | None:
    if val is None:
        return None
    if isinstance(val, date):
        return val
    for fmt in ("%Y-%m-%d", "%b %d %Y", "%B %d %Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(str(val).strip(), fmt).date()
        except ValueError:
            pass
    return None


def _box_office_raw(item: dict) -> float:
    """Extract numeric box office value in millions."""
    raw = item.get("boxOfficeRaw") or item.get("boxOffice", 0)
    if isinstance(raw, (int, float)):
        return float(raw) / 1_000_000 if raw > 1_000 else float(raw)
    return 0.0


# ── Tool 1: detect_date_conflicts ─────────────────────────────────────────────

def detect_date_conflicts(
    titles: list[dict],
    window_days: int = 7,
) -> dict:
    """
    Find titles whose release dates fall within `window_days` of each other.
    A conflict is defined as: two different distributors releasing on the same
    date or within the given window.

    Args:
        titles: list of title dicts (from /title-view or /calendar-view)
        window_days: proximity threshold for a "conflict" (default 7 days)

    Returns:
        {
          "total_conflicts": int,
          "conflicts": [ {date, titles: [...], severity: "HIGH|MEDIUM|LOW"} ]
        }
    """
    dated: list[dict] = []
    for t in titles:
        d = _parse_date(t.get("releaseDate") or t.get("eventDate"))
        if d:
            dated.append({**t, "_date": d})

    dated.sort(key=lambda x: x["_date"])

    conflicts: list[dict] = []
    seen_pairs: set = set()

    for i, a in enumerate(dated):
        for j in range(i + 1, len(dated)):
            b = dated[j]
            diff = abs((b["_date"] - a["_date"]).days)
            if diff > window_days:
                break

            pair_key = tuple(sorted([
                str(a.get("titleId") or a.get("titleName", i)),
                str(b.get("titleId") or b.get("titleName", j)),
            ]))
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)

            bo_sum = _box_office_raw(a) + _box_office_raw(b)
            severity = "HIGH" if bo_sum > 300 else ("MEDIUM" if bo_sum > 100 else "LOW")

            same_day = a["_date"] == b["_date"]
            conflicts.append({
                "date_a":       str(a["_date"]),
                "date_b":       str(b["_date"]),
                "days_apart":   diff,
                "same_day":     same_day,
                "title_a":      a.get("titleName", "Unknown"),
                "distributor_a":a.get("distributor", "?"),
                "title_b":      b.get("titleName", "Unknown"),
                "distributor_b":b.get("distributor", "?"),
                "combined_box_office_M": round(bo_sum, 1),
                "severity":     severity,
            })

    conflicts.sort(key=lambda x: (x["severity"] != "HIGH", x["severity"] != "MEDIUM", x["days_apart"]))

    return {
        "total_conflicts": len(conflicts),
        "window_days_used": window_days,
        "conflicts": conflicts[:20],   # cap at 20 for LLM readability
    }


# ── Tool 2: prioritize_events ─────────────────────────────────────────────────

def prioritize_events(
    titles: list[dict],
    horizon_days: int = 30,
) -> dict:
    """
    Rank upcoming events by urgency (days until release) and business weight (box office).

    Args:
        titles: list of title dicts
        horizon_days: only include titles releasing within this many days

    Returns:
        { "horizon_days": int, "ranked": [ {rank, title, days_until, priority} ] }
    """
    today = date.today()
    upcoming: list[dict] = []

    for t in titles:
        d = _parse_date(t.get("releaseDate") or t.get("eventDate"))
        if d is None:
            continue
        days_until = (d - today).days
        if 0 <= days_until <= horizon_days:
            score = (horizon_days - days_until) * 2 + _box_office_raw(t) * 0.5
            upcoming.append({
                "titleName":    t.get("titleName", "?"),
                "distributor":  t.get("distributor", "?"),
                "releaseDate":  str(d),
                "days_until":   days_until,
                "boxOffice_M":  round(_box_office_raw(t), 1),
                "status":       t.get("status", "?"),
                "_score":       score,
            })

    upcoming.sort(key=lambda x: -x["_score"])

    ranked = []
    for i, item in enumerate(upcoming, 1):
        days = item["days_until"]
        priority = "CRITICAL" if days <= 3 else ("HIGH" if days <= 10 else ("MEDIUM" if days <= 20 else "LOW"))
        ranked.append({
            "rank":        i,
            "priority":    priority,
            "title":       item["titleName"],
            "distributor": item["distributor"],
            "releaseDate": item["releaseDate"],
            "days_until":  days,
            "boxOffice_M": item["boxOffice_M"],
        })

    return {
        "horizon_days":   horizon_days,
        "total_upcoming": len(ranked),
        "ranked":         ranked,
    }


# ── Tool 3: detect_changes ────────────────────────────────────────────────────

def detect_changes(
    current_titles: list[dict],
    snapshot_data: Any,
) -> dict:
    """
    Compare current title list against a previously saved snapshot.
    Identifies: new titles, removed titles, date/status changes.

    Args:
        current_titles: live data from API
        snapshot_data: saved snapshot (from AgentMemory.diff_snapshot)

    Returns:
        { "has_changes": bool, "added": [...], "removed": [...], "modified": [...] }
    """
    if not snapshot_data or not isinstance(snapshot_data, list):
        return {
            "has_changes": False,
            "reason": "No previous snapshot to compare against",
        }

    old_by_id   = {str(t.get("titleId", t.get("titleName", ""))): t for t in snapshot_data}
    cur_by_id   = {str(t.get("titleId", t.get("titleName", ""))): t for t in current_titles}

    old_ids = set(old_by_id.keys())
    cur_ids = set(cur_by_id.keys())

    added   = [cur_by_id[k]["titleName"] for k in (cur_ids - old_ids)]
    removed = [old_by_id[k]["titleName"] for k in (old_ids - cur_ids)]

    modified = []
    for tid in old_ids & cur_ids:
        old_t = old_by_id[tid]
        new_t = cur_by_id[tid]
        changes = {}
        for field in ("releaseDate", "status", "theatricalDate", "windowDays"):
            if str(old_t.get(field, "")) != str(new_t.get(field, "")):
                changes[field] = {"from": old_t.get(field), "to": new_t.get(field)}
        if changes:
            modified.append({"title": new_t.get("titleName", tid), "changes": changes})

    return {
        "has_changes":    bool(added or removed or modified),
        "titles_added":   added,
        "titles_removed": removed,
        "titles_modified":modified,
        "summary": (
            f"{len(added)} added, {len(removed)} removed, {len(modified)} modified"
            if (added or removed or modified) else "No changes detected"
        ),
    }


# ── Tool 4: analyze_trends ────────────────────────────────────────────────────

def analyze_trends(titles: list[dict]) -> dict:
    """
    Identify patterns across the full title catalogue.
    Looks at: genre distribution, distributor share, average window lengths,
    release clustering by month, status ratios.

    Args:
        titles: full list of title dicts

    Returns:
        { "by_distributor": {...}, "by_genre": {...}, "by_month": {...},
          "avg_window_days": float, "status_breakdown": {...}, "insights": [...] }
    """
    by_dist:   dict = defaultdict(int)
    by_genre:  dict = defaultdict(int)
    by_month:  dict = defaultdict(int)
    by_status: dict = defaultdict(int)
    windows:   list = []

    for t in titles:
        by_dist[t.get("distributor", "?")] += 1
        by_genre[t.get("genre", "?")] += 1
        by_status[t.get("status", "?")] += 1

        w = t.get("windowDays")
        if isinstance(w, int) and w > 0:
            windows.append(w)

        d = _parse_date(t.get("releaseDate") or t.get("eventDate"))
        if d:
            by_month[d.strftime("%Y-%m")] += 1

    avg_window = round(sum(windows) / len(windows), 1) if windows else 0

    # Generate plain-English insights
    insights: list[str] = []
    top_dist  = max(by_dist,  key=by_dist.get)  if by_dist  else None
    top_genre = max(by_genre, key=by_genre.get) if by_genre else None
    busiest   = max(by_month, key=by_month.get) if by_month else None

    if top_dist:
        insights.append(f"{top_dist} has the most titles ({by_dist[top_dist]})")
    if top_genre:
        insights.append(f"{top_genre} is the dominant genre ({by_genre[top_genre]} titles)")
    if busiest:
        insights.append(f"{busiest} is the busiest release month ({by_month[busiest]} titles)")
    if avg_window:
        insights.append(f"Average VOD window is {avg_window} days")

    pending_count = by_status.get("Pending", 0)
    if pending_count:
        insights.append(f"{pending_count} titles still have unconfirmed release dates")

    return {
        "total_titles":      len(titles),
        "by_distributor":    dict(sorted(by_dist.items(),  key=lambda x: -x[1])),
        "by_genre":          dict(sorted(by_genre.items(), key=lambda x: -x[1])),
        "by_month":          dict(sorted(by_month.items())),
        "status_breakdown":  dict(by_status),
        "avg_window_days":   avg_window,
        "insights":          insights,
    }


# ── Tool 5: generate_roadmap ──────────────────────────────────────────────────

def generate_roadmap(
    titles: list[dict],
    horizon_days: int = 60,
) -> dict:
    """
    Build a week-by-week preparation timeline for upcoming releases.
    Each week lists: what's releasing, what to prepare, priority level.

    Args:
        titles: list of title dicts
        horizon_days: how many days ahead to plan (default 60)

    Returns:
        { "weeks": [ {week_label, start, end, releases: [...], action} ] }
    """
    today = date.today()
    end_date = today + timedelta(days=horizon_days)

    # Bucket titles by week
    weeks: dict[int, list] = defaultdict(list)
    for t in titles:
        d = _parse_date(t.get("releaseDate") or t.get("eventDate"))
        if d is None or d < today or d > end_date:
            continue
        week_num = (d - today).days // 7
        weeks[week_num].append({
            "title":       t.get("titleName", "?"),
            "distributor": t.get("distributor", "?"),
            "date":        str(d),
            "status":      t.get("status", "?"),
            "boxOffice_M": round(_box_office_raw(t), 1),
        })

    roadmap_weeks = []
    for week_num in sorted(weeks.keys()):
        week_start = today + timedelta(days=week_num * 7)
        week_end   = week_start + timedelta(days=6)
        releases   = sorted(weeks[week_num], key=lambda x: x["date"])

        has_high_bo = any(r["boxOffice_M"] > 150 for r in releases)
        has_pending = any(r["status"] == "Pending" for r in releases)

        if week_num == 0:
            action = "THIS WEEK — immediate action required"
        elif week_num == 1:
            action = "NEXT WEEK — finalize preparations"
        elif has_high_bo:
            action = "HIGH PRIORITY — major release, ensure readiness"
        elif has_pending:
            action = "MONITOR — pending titles may shift"
        else:
            action = "Standard monitoring"

        roadmap_weeks.append({
            "week":       f"Week {week_num + 1}" if week_num > 0 else "This Week",
            "start_date": str(week_start),
            "end_date":   str(week_end),
            "releases":   releases,
            "action":     action,
        })

    return {
        "horizon_days":  horizon_days,
        "total_weeks":   len(roadmap_weeks),
        "roadmap":       roadmap_weeks,
    }


# ── Quick self-test ────────────────────────────────────────────────────────────

if __name__ == "__main__":
    sample = [
        {"titleId": 1, "titleName": "Avatar 3",    "distributor": "FOX", "releaseDate": "2026-03-01", "boxOfficeRaw": 350_000_000, "windowDays": 90, "status": "Confirmed"},
        {"titleId": 2, "titleName": "Aquaman 3",   "distributor": "WB",  "releaseDate": "2026-03-05", "boxOfficeRaw": 140_000_000, "windowDays": 75, "status": "Confirmed"},
        {"titleId": 3, "titleName": "Spider-Man 4","distributor": "SON", "releaseDate": "2026-03-01", "boxOfficeRaw": 420_000_000, "windowDays": 92, "status": "Confirmed"},
        {"titleId": 4, "titleName": "Sonic 5",     "distributor": "PMT", "releaseDate": "2026-04-15", "boxOfficeRaw": 143_000_000, "windowDays": 72, "status": "Pending"},
    ]

    print("=== Conflicts ===")
    print(json.dumps(detect_date_conflicts(sample), indent=2))

    print("\n=== Prioritize ===")
    print(json.dumps(prioritize_events(sample, horizon_days=90), indent=2))

    print("\n=== Trends ===")
    print(json.dumps(analyze_trends(sample), indent=2))

    print("\n=== Roadmap ===")
    print(json.dumps(generate_roadmap(sample, horizon_days=90), indent=2))
