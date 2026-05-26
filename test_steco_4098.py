"""
STECO-4098: Duplicate Events Displayed Without Assigned Dates in Event Screen.

1. Login and screenshot the Events page
2. Call the CSC API to get ALL events (not just 20 per page)
3. Analyze for duplicates and missing dates
4. Capture screenshots, save data

Run:
    uv run test_steco_4098.py
"""

import json
import os
import sys
import time
from pathlib import Path
from collections import Counter

import requests as http_req
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright, TimeoutError as PwTimeout

load_dotenv()

_here = Path(__file__).resolve().parent
sys.path.insert(0, str(_here / "src" / "agent"))

from okta_auth import (
    _fill_okta_email, _fill_okta_password, _select_push_notification,
    _wait_for_redirect_token, save_token, load_cached_token, OKTA_EMAIL, MFA_TIMEOUT,
)

SCREENSHOT_DIR = _here / "test_screenshots" / "steco4098"
SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)

TARGET_URL = "https://cscalendar-stage.warnerbros.com"
API_URL = "https://cscalendar-api-stage.warnerbros.com"
_step = 0


def _p(msg):
    try:
        print(msg)
    except UnicodeEncodeError:
        print(msg.encode("ascii", errors="replace").decode("ascii"))


def shot(page, name):
    global _step
    _step += 1
    fname = f"{_step:02d}_{name}.png"
    page.screenshot(path=str(SCREENSHOT_DIR / fname), full_page=False)
    _p(f"  [Screenshot {_step}] {fname}")
    return fname


def ensure_logged_in(page):
    _p("\n--- Authenticating ---")
    page.goto(TARGET_URL, wait_until="networkidle", timeout=60_000)
    time.sleep(2)
    if "/calendar" in page.url:
        _p("  Already authenticated.")
        return
    _p("  Okta login...")
    _fill_okta_email(page)
    _fill_okta_password(page)
    page.wait_for_timeout(2000)
    _select_push_notification(page)
    _p("\n  >>> Approve Okta Verify push! <<<\n")
    token = _wait_for_redirect_token(page, target_url=TARGET_URL)
    save_token(token)
    page.wait_for_load_state("networkidle", timeout=30_000)
    page.wait_for_timeout(3000)
    _p(f"  Logged in: {page.url}")


def extract_events_from_table(page) -> list[dict]:
    """Extract events from the visible table, accounting for the icon column."""
    return page.evaluate("""() => {
        const rows = document.querySelectorAll('table tbody tr');
        const data = [];
        for (const row of rows) {
            const cells = row.querySelectorAll('td');
            // Columns: [icon], EVENT, MANUAL ADD, DATE/RANGE, [filter], LOCATION, NOTES, [filter]
            // The EVENT name is typically in the second cell (index 1)
            const texts = Array.from(cells).map(c => c.innerText.trim());
            // Find the cell that looks like an event name (non-empty, not just "-" or a date)
            let event = '', manual = '', dateRange = '', location = '', notes = '';
            for (let i = 0; i < texts.length; i++) {
                const t = texts[i];
                if (!event && t && t !== '-' && !t.match(/^\\d{2}\\/\\d{2}/)) {
                    event = t;
                } else if (event && !manual && (t === '-' || t === '')) {
                    manual = t;
                } else if (event && !dateRange && (t.match(/\\d{2}\\/\\d{2}/) || t === '-')) {
                    dateRange = t;
                } else if (dateRange && !location && t && t.length < 20) {
                    location = t;
                } else if (location && !notes) {
                    notes = t;
                }
            }
            if (event || dateRange) {
                data.push({ event, manual_add: manual, date_range: dateRange, location, notes });
            }
        }
        return data;
    }""")


def fetch_events_via_api(token: str) -> list[dict]:
    """Call the CSC API directly to get all events."""
    headers = {
        "Authorization": token,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }

    endpoints = ["/event-data", "/event", "/page/data"]

    for ep in endpoints:
        url = f"{API_URL}{ep}"
        _p(f"  Trying API: GET {url}")
        try:
            resp = http_req.get(url, headers=headers, timeout=15)
            _p(f"    Status: {resp.status_code} ({len(resp.content)} bytes)")
            if resp.status_code == 200:
                ct = resp.headers.get("content-type", "")
                if "json" in ct:
                    data = resp.json()
                    if isinstance(data, list):
                        _p(f"    Got {len(data)} items")
                        return data
                    elif isinstance(data, dict):
                        for key in ["events", "data", "content", "results", "items"]:
                            if key in data and isinstance(data[key], list):
                                _p(f"    Got {len(data[key])} items from '{key}'")
                                return data[key]
                        _p(f"    Keys: {list(data.keys())[:10]}")
                        return [data]
        except Exception as e:
            _p(f"    Error: {e}")

    return []


def analyze_events(events: list[dict], source: str):
    """Analyze events for duplicates and missing dates."""
    _p(f"\n{'='*60}")
    _p(f"  ANALYSIS ({source}) - {len(events)} events")
    _p(f"{'='*60}")

    # Get event names
    names = []
    no_date = []
    for e in events:
        name = e.get("event") or e.get("eventName") or e.get("name") or e.get("title") or ""
        date = e.get("date_range") or e.get("eventDate") or e.get("date") or e.get("startDate") or ""
        if name:
            names.append(name)
        if name and (not date or date == "-" or date == "null"):
            no_date.append({"name": name, "raw": e})

    # Duplicates
    name_counts = Counter(names)
    duplicates = {n: c for n, c in name_counts.items() if c > 1}

    _p(f"\n  Total events:          {len(events)}")
    _p(f"  Unique event names:    {len(set(names))}")
    _p(f"  Duplicate events:      {len(duplicates)}")
    _p(f"  Events without dates:  {len(no_date)}")

    if duplicates:
        _p(f"\n  DUPLICATE EVENTS:")
        for name, count in sorted(duplicates.items(), key=lambda x: -x[1])[:30]:
            _p(f"    '{name}' x{count}")
            matching = [e for e in events
                        if (e.get("event") or e.get("eventName") or e.get("name") or "") == name]
            for m in matching[:5]:
                date = m.get("date_range") or m.get("eventDate") or m.get("date") or m.get("startDate") or "NO DATE"
                _p(f"      -> date='{date}'")

    if no_date:
        _p(f"\n  EVENTS WITHOUT DATES:")
        for e in no_date[:20]:
            _p(f"    '{e['name']}'")

    # Duplicates without dates (the actual bug)
    dupes_no_date = []
    for name, count in duplicates.items():
        matching = [e for e in events
                    if (e.get("event") or e.get("eventName") or e.get("name") or "") == name]
        for m in matching:
            date = m.get("date_range") or m.get("eventDate") or m.get("date") or m.get("startDate") or ""
            if not date or date == "-" or date == "null":
                dupes_no_date.append({"name": name, "total": count, "entry": m})

    if dupes_no_date:
        _p(f"\n  BUG: DUPLICATE EVENTS WITHOUT DATES ({len(dupes_no_date)}):")
        for d in dupes_no_date[:20]:
            _p(f"    '{d['name']}' (appears {d['total']}x total, this entry has no date)")

    return {
        "total": len(events),
        "unique": len(set(names)),
        "duplicates": duplicates,
        "no_date_count": len(no_date),
        "dupes_no_date_count": len(dupes_no_date),
    }


def main():
    _p("""
+----------------------------------------------------------+
|  STECO-4098: Duplicate Events Without Assigned Dates     |
|  Environment: STAGE                                      |
|  URL: https://cscalendar-stage.warnerbros.com            |
+----------------------------------------------------------+
    """)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False, slow_mo=200)
        context = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/145.0.0.0 Safari/537.36"
            ),
        )
        page = context.new_page()

        try:
            ensure_logged_in(page)
            token = load_cached_token() or ""

            # Step 1: Navigate to Events
            _p("\n--- Step 1: Navigate to Event Management ---")
            page.goto(f"{TARGET_URL}/event-management", wait_until="networkidle", timeout=30_000)
            page.wait_for_timeout(3000)
            shot(page, "events_page")

            # Step 2: Extract from visible table
            _p("\n--- Step 2: Extract visible table data ---")
            table_events = extract_events_from_table(page)
            _p(f"  Extracted {len(table_events)} events from page 1")
            for e in table_events[:5]:
                _p(f"    {e}")

            # Check pagination
            pag = page.evaluate("""() => {
                const el = document.querySelector('[class*="paginator"], [class*="pagination"]');
                return el ? el.innerText : '';
            }""")
            _p(f"  Pagination: {pag.strip()[:100]}")

            # Scroll down and capture
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(1000)
            shot(page, "events_scrolled_down")
            page.evaluate("window.scrollTo(0, 0)")

            # Step 3: Intercept API calls to find the event data endpoint
            _p("\n--- Step 3: Intercept API calls ---")
            api_events = []

            def on_response(response):
                url = response.url
                if API_URL in url and response.status == 200:
                    ct = response.headers.get("content-type", "")
                    if "json" in ct:
                        try:
                            data = response.json()
                            if isinstance(data, list) and len(data) > 10:
                                api_events.extend(data)
                                _p(f"    Intercepted: {url} ({len(data)} items)")
                            elif isinstance(data, dict):
                                for key in ["events", "data", "content"]:
                                    if key in data and isinstance(data[key], list):
                                        api_events.extend(data[key])
                                        _p(f"    Intercepted: {url} -> {key} ({len(data[key])} items)")
                        except Exception:
                            pass

            page.on("response", on_response)
            page.reload(wait_until="networkidle", timeout=30_000)
            page.wait_for_timeout(3000)
            shot(page, "after_reload_with_intercept")

            _p(f"  Intercepted {len(api_events)} events from API calls")

            # Step 4: Also try direct API calls
            _p("\n--- Step 4: Direct API calls ---")
            if token:
                direct_events = fetch_events_via_api(token)
            else:
                direct_events = []

            # Use whichever source has more data
            all_events = api_events if len(api_events) > len(direct_events) else direct_events
            source = "network_intercept" if len(api_events) > len(direct_events) else "direct_api"

            if not all_events:
                _p("  No API data obtained. Using table extraction.")
                all_events = table_events
                source = "table_extraction"

            # Step 5: Analyze
            _p("\n--- Step 5: Analyze for duplicates and missing dates ---")
            results = analyze_events(all_events, source)

            # Save full data
            (SCREENSHOT_DIR / "all_events.json").write_text(
                json.dumps(all_events[:200], indent=2, default=str), encoding="utf-8"
            )
            (SCREENSHOT_DIR / "analysis_results.json").write_text(
                json.dumps(results, indent=2, default=str), encoding="utf-8"
            )

            shot(page, "final_state")

        except Exception as e:
            _p(f"\n  ERROR: {e}")
            shot(page, "error_state")
            import traceback
            traceback.print_exc()
        finally:
            _p(f"\n  Screenshots: {SCREENSHOT_DIR}")
            _p(f"  Total: {_step}")
            _p("\n  Browser open 30s. Ctrl+C to close.")
            try:
                page.wait_for_timeout(30_000)
            except (KeyboardInterrupt, Exception):
                pass
            browser.close()


if __name__ == "__main__":
    main()
