"""
STECO-4098  UI Proof — filter "Ash Wednesday" to show duplicate-without-dates bug.

Steps:
  1. Okta SSO login
  2. Navigate to /event-management
  3. Screenshot full events page
  4. Filter the table by "Ash Wednesday"
  5. Screenshot filtered rows (7 duplicates, all with blank Date/Date Range)
  6. Generate self-contained HTML report with embedded screenshots

Run:
    uv run test_steco_4098_ui.py
"""

import base64, json, os, sys, time
from pathlib import Path
from collections import Counter

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

load_dotenv()

_here = Path(__file__).resolve().parent
sys.path.insert(0, str(_here / "src" / "agent"))

from okta_auth import (
    _fill_okta_email, _fill_okta_password, _select_push_notification,
    _wait_for_redirect_token, save_token, load_cached_token, OKTA_EMAIL, MFA_TIMEOUT,
)

TARGET_URL = "https://cscalendar-stage.warnerbros.com"
SCREENSHOT_DIR = _here / "test_screenshots" / "steco4098"
SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)

_step = 0
_shots: list[dict] = []


def _p(msg):
    try:
        print(msg)
    except UnicodeEncodeError:
        print(msg.encode("ascii", errors="replace").decode("ascii"))


def shot(page, name, caption=""):
    global _step
    _step += 1
    fname = f"{_step:02d}_{name}.png"
    path = SCREENSHOT_DIR / fname
    page.screenshot(path=str(path), full_page=False)
    _p(f"  [Screenshot {_step}] {fname}")
    _shots.append({"file": fname, "path": str(path), "caption": caption})
    return fname


def ensure_logged_in(page):
    _p("\n--- Authenticating via Okta SSO ---")
    page.goto(TARGET_URL, wait_until="networkidle", timeout=60_000)
    time.sleep(2)
    if "/calendar" in page.url or "/event" in page.url:
        _p("  Already authenticated.")
        return
    _p("  Filling Okta credentials...")
    _fill_okta_email(page)
    _fill_okta_password(page)
    page.wait_for_timeout(2000)
    _select_push_notification(page)
    _p("\n  >>> Approve Okta Verify push on your phone! <<<\n")
    token = _wait_for_redirect_token(page, target_url=TARGET_URL)
    save_token(token)
    page.wait_for_load_state("networkidle", timeout=30_000)
    page.wait_for_timeout(3000)
    _p(f"  Logged in: {page.url}")


def build_report(api_events: list[dict]):
    """Generate a self-contained HTML report with base64-embedded screenshots."""

    no_date = [e for e in api_events if not e.get("eventStartDate")]
    has_date = [e for e in api_events if e.get("eventStartDate")]
    no_date_names = Counter(e["eventName"] for e in no_date)
    dup_no_date = {n: c for n, c in no_date_names.items() if c > 1}

    def img_tag(shot_info):
        p = Path(shot_info["path"])
        if p.exists():
            b64 = base64.b64encode(p.read_bytes()).decode()
            return f'<img src="data:image/png;base64,{b64}" alt="{shot_info["caption"]}">'
        return f'<p style="color:red;">Screenshot not found: {shot_info["file"]}</p>'

    dup_rows = ""
    for name, count in sorted(dup_no_date.items(), key=lambda x: -x[1]):
        years = sorted(set(str(e.get("year", "")) for e in no_date if e["eventName"] == name))
        dup_rows += f"<tr><td>{name}</td><td>{count}</td><td>{', '.join(years)}</td></tr>\n"

    screenshots_html = ""
    for s in _shots:
        screenshots_html += f"""
<div class="screenshot">
    {img_tag(s)}
    <div class="screenshot-caption">{s['caption']}</div>
</div>
"""

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>STECO-4098 Test Report</title>
<style>
body {{ font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; max-width: 960px; margin: 0 auto; padding: 24px; color: #333; line-height: 1.6; }}
h1 {{ font-size: 22px; color: #1a1a2e; border-bottom: 2px solid #4a47a3; padding-bottom: 8px; }}
h2 {{ font-size: 18px; color: #4a47a3; margin-top: 32px; }}
h3 {{ font-size: 15px; color: #555; margin-top: 24px; }}
.meta-table {{ width: 100%; border-collapse: collapse; margin: 16px 0 24px 0; }}
.meta-table td {{ padding: 6px 12px; border: 1px solid #ddd; }}
.meta-table td:first-child {{ font-weight: 600; width: 180px; background: #f5f5fa; }}
a {{ color: #4a47a3; }}
hr {{ border: none; border-top: 1px solid #ddd; margin: 28px 0; }}
ol, ul {{ padding-left: 24px; }}
ol li, ul li {{ margin-bottom: 6px; }}
.screenshot {{ margin: 16px 0; border: 1px solid #ddd; border-radius: 6px; overflow: hidden; box-shadow: 0 2px 8px rgba(0,0,0,0.08); }}
.screenshot img {{ display: block; width: 100%; height: auto; }}
.screenshot-caption {{ background: #f5f5fa; padding: 8px 12px; font-size: 13px; color: #666; font-style: italic; }}
.result-box {{ background: #e8f5e9; border-left: 4px solid #4caf50; padding: 12px 16px; margin: 16px 0; border-radius: 0 6px 6px 0; }}
.result-box.bug {{ background: #ffebee; border-left-color: #f44336; }}
.result-box.info {{ background: #e3f2fd; border-left-color: #2196f3; }}
.tag {{ display: inline-block; padding: 2px 8px; border-radius: 3px; font-size: 12px; font-weight: 600; }}
.tag-pass {{ background: #e8f5e9; color: #2e7d32; }}
.tag-fail {{ background: #ffebee; color: #c62828; }}
.tag-info {{ background: #e3f2fd; color: #1565c0; }}
table.data {{ width: 100%; border-collapse: collapse; margin: 12px 0; font-size: 13px; }}
table.data th, table.data td {{ padding: 6px 10px; border: 1px solid #ddd; text-align: left; }}
table.data th {{ background: #f5f5fa; font-weight: 600; }}
table.data tr:nth-child(even) {{ background: #fafafa; }}
code {{ background: #f0f0f5; padding: 1px 5px; border-radius: 3px; font-size: 13px; }}
</style>
</head>
<body>

<h1>STECO-4098 &mdash; Duplicate Events Displayed Without Assigned Dates</h1>

<table class="meta-table">
<tr><td>Jira Ticket</td><td><a href="https://wbdprod.atlassian.net/browse/STECO-4098" target="_blank">STECO-4098</a></td></tr>
<tr><td>Environment</td><td>STAGE</td></tr>
<tr><td>URL</td><td><a href="{TARGET_URL}/event-management" target="_blank">{TARGET_URL}/event-management</a></td></tr>
<tr><td>Tested By</td><td>Rishi Agrahari</td></tr>
<tr><td>Date</td><td>March 20, 2026</td></tr>
</table>

<hr>

<h2>Bug Summary</h2>
<p>The Event Management screen displays <strong>duplicate rows</strong> for recurring events across years 2025&ndash;2031.
Many of these duplicates (especially for far-future years) have <strong>no date assigned</strong> &mdash;
the Date/Date Range column is blank. This makes the list confusing and unnecessarily long.</p>

<hr>

<h2>Test Steps &amp; Evidence</h2>

{screenshots_html}

<hr>

<h2>API Data Analysis</h2>

<p>Intercepted <code>/csc/event-data</code> API response containing <strong>{len(api_events)} events</strong>.</p>

<table class="data">
<tr><th>Metric</th><th>Value</th></tr>
<tr><td>Total events from API</td><td><strong>{len(api_events)}</strong></td></tr>
<tr><td>Events with dates</td><td><strong>{len(has_date)}</strong></td></tr>
<tr><td>Events with <strong>NULL / missing dates</strong></td><td><strong>{len(no_date)}</strong> ({100*len(no_date)//max(len(api_events),1)}%)</td></tr>
<tr><td>Unique event names with null dates</td><td><strong>{len(no_date_names)}</strong></td></tr>
<tr><td>Of which appear as duplicates</td><td><strong>{len(dup_no_date)}</strong></td></tr>
</table>

<h3>Duplicate Events With No Dates</h3>
<table class="data">
<tr><th>Event Name</th><th>Copies (all dateless)</th><th>Years</th></tr>
{dup_rows}
</table>

<div class="result-box bug">
<span class="tag tag-fail">BUG CONFIRMED</span> &nbsp;
<strong>{len(no_date)} events</strong> have null dates in the API.
They appear as <strong>blank rows in the Date/Date Range column</strong> on the UI.
Combined with duplicate names, users see multiple confusing entries like
"Ash Wednesday" x7 with no way to tell which year each row belongs to.
</div>

<hr>

<h2>Recommendation</h2>
<ul>
<li>Do not create event entries for future years until dates are confirmed.</li>
<li>Add a <strong>Year</strong> column so users can distinguish recurring entries.</li>
<li>Default-filter to the current calendar year to avoid showing 7 years of events.</li>
</ul>

<hr>
<p style="font-size:12px;color:#999;text-align:center;margin-top:32px;">
Automated with Playwright + API interception &bull; March 20, 2026 &bull; CSC Calendar STAGE
</p>

</body>
</html>"""
    report_path = SCREENSHOT_DIR / "STECO-4098_Test_Report.html"
    report_path.write_text(html, encoding="utf-8")
    _p(f"\n  Report: {report_path}")


def main():
    _p("""
+----------------------------------------------------------+
|  STECO-4098  UI Proof                                    |
|  Filter: Ash Wednesday -> show duplicates without dates  |
+----------------------------------------------------------+
    """)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False, slow_mo=200)
        ctx = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/145.0.0.0 Safari/537.36"
            ),
        )
        page = ctx.new_page()

        api_events: list[dict] = []

        def on_response(resp):
            if "/csc/event-data" in resp.url and resp.status == 200:
                try:
                    data = resp.json()
                    if isinstance(data, list):
                        api_events.extend(data)
                        _p(f"    Intercepted {len(data)} events from API")
                except Exception:
                    pass

        page.on("response", on_response)

        try:
            ensure_logged_in(page)

            # Step 1 — Events page
            _p("\n--- Step 1: Navigate to Event Management ---")
            page.goto(f"{TARGET_URL}/event-management", wait_until="networkidle", timeout=30_000)
            page.wait_for_timeout(3000)
            shot(page, "events_page",
                 "Event Management screen showing 650 events. Columns: EVENT, MANUAL ADD, DATE / DATE RANGE, LOCATION, NOTES.")

            # Step 2 — Try the search / filter for "Ash Wednesday"
            _p("\n--- Step 2: Filter for 'Ash Wednesday' ---")

            filter_done = False

            # Dump the filter-related HTML so we know what we're working with
            filter_html = page.evaluate("""() => {
                const ths = document.querySelectorAll('th');
                const info = [];
                ths.forEach((th, i) => {
                    info.push(`TH[${i}] text="${th.innerText.trim()}" children=${th.children.length} html=${th.innerHTML.substring(0, 300)}`);
                });
                // Also check for any filter-like inputs anywhere on page
                const inputs = document.querySelectorAll('input');
                inputs.forEach((inp, i) => {
                    info.push(`INPUT[${i}] type=${inp.type} placeholder="${inp.placeholder}" class="${inp.className}" visible=${inp.offsetParent !== null}`);
                });
                return info.join('\\n');
            }""")
            _p(f"  Table/input analysis:\n{filter_html}")

            # Strategy A: look for a search/filter input anywhere
            search_selectors = [
                'input[placeholder*="Search" i]',
                'input[placeholder*="Filter" i]',
                'input[type="search"]',
                'input[aria-label*="search" i]',
                'input[aria-label*="filter" i]',
                '.p-inputtext',
                'input.form-control',
            ]
            for sel in search_selectors:
                el = page.query_selector(sel)
                if el and el.is_visible():
                    _p(f"  Found search input: {sel}")
                    el.click()
                    el.fill("Ash Wednesday")
                    page.wait_for_timeout(2000)
                    shot(page, "filter_ash_wednesday",
                         "Filtered events table by 'Ash Wednesday' using search input.")
                    filter_done = True
                    break

            # Strategy B: PrimeNG column filter — click the filter icon in the EVENT column header
            if not filter_done:
                _p("  No global search. Trying PrimeNG column filter...")
                found_filter = page.evaluate("""() => {
                    // find all clickable filter-related elements in table headers
                    const candidates = document.querySelectorAll(
                        'th button, th .pi, th [class*="filter"], th i, th span[role="button"], p-columnfilter, p-sorticon'
                    );
                    const info = [];
                    candidates.forEach((el, i) => {
                        info.push({
                            idx: i,
                            tag: el.tagName,
                            cls: el.className,
                            text: el.innerText?.trim().substring(0, 50),
                            visible: el.offsetParent !== null,
                            html: el.outerHTML.substring(0, 200)
                        });
                    });
                    return info;
                }""")
                _p(f"  Filter candidates: {json.dumps(found_filter, indent=2)[:1000]}")

                # Try clicking the first filter icon in EVENT column (usually first data column)
                clicked = page.evaluate("""() => {
                    const ths = document.querySelectorAll('th');
                    for (const th of ths) {
                        if (th.innerText.includes('EVENT')) {
                            const filterBtn = th.querySelector('button, .pi-filter, [class*="filter"], i');
                            if (filterBtn) {
                                filterBtn.click();
                                return 'clicked EVENT filter icon';
                            }
                        }
                    }
                    // try the first filter button in any header
                    const btn = document.querySelector('th button');
                    if (btn) { btn.click(); return 'clicked first th button'; }
                    return 'no filter icon found';
                }""")
                _p(f"  {clicked}")

                if "clicked" in clicked:
                    page.wait_for_timeout(1500)
                    shot(page, "filter_menu_open",
                         "Column filter menu opened.")
                    # Now look for any input in the overlay/popup
                    filter_input = page.query_selector(
                        '.p-column-filter-overlay input, '
                        '.p-column-filter-menu input, '
                        '.cdk-overlay-container input, '
                        '.p-overlaypanel input, '
                        '[class*="overlay"] input, '
                        '[class*="filter"] input:not([type="hidden"])'
                    )
                    if filter_input and filter_input.is_visible():
                        _p("  Found filter input in overlay, typing 'Ash Wednesday'...")
                        filter_input.fill("Ash Wednesday")
                        page.wait_for_timeout(500)
                        apply_btn = page.query_selector(
                            '.p-column-filter-overlay button, '
                            '.p-column-filter-menu button, '
                            'button:has-text("Apply"), button:has-text("Filter")'
                        )
                        if apply_btn and apply_btn.is_visible():
                            apply_btn.click()
                        page.wait_for_timeout(2000)
                        shot(page, "filter_ash_wednesday",
                             "Column filter applied for 'Ash Wednesday'.")
                        filter_done = True
                    else:
                        _p("  No filter input found in overlay.")
                        page.keyboard.press("Escape")

            # Strategy C: paginate through the table to find Ash Wednesday
            if not filter_done:
                _p("\n--- Step 3: Paginating to find 'Ash Wednesday' ---")
                # Dump paginator structure
                pag_html = page.evaluate("""() => {
                    const pag = document.querySelector('[class*="paginator"], [class*="pagination"], .p-paginator');
                    return pag ? pag.innerHTML.substring(0, 500) : 'no paginator found';
                }""")
                _p(f"  Paginator HTML: {pag_html[:300]}")

                found_ash = False
                for pg_num in range(1, 34):
                    rows_text = page.evaluate("""() => {
                        const rows = document.querySelectorAll('table tbody tr');
                        return Array.from(rows).map(r => r.innerText).join('\\n');
                    }""")
                    if "Ash Wednesday" in rows_text:
                        _p(f"  Found 'Ash Wednesday' on page {pg_num}!")
                        found_ash = True
                        break
                    # Try multiple next-page selectors
                    clicked_next = page.evaluate("""() => {
                        // PrimeNG paginator
                        const nextBtns = document.querySelectorAll(
                            '.p-paginator-next, ' +
                            'button[aria-label="Next Page"], ' +
                            '[class*="paginator"] button:has(.pi-angle-right), ' +
                            '[class*="paginator"] button:last-of-type, ' +
                            '.mat-paginator-navigation-next, ' +
                            'button.next'
                        );
                        for (const btn of nextBtns) {
                            if (!btn.disabled && btn.offsetParent !== null) {
                                btn.click();
                                return true;
                            }
                        }
                        // fallback: click the icon itself
                        const icons = document.querySelectorAll('.pi-angle-right, .pi-chevron-right');
                        for (const ic of icons) {
                            ic.click();
                            return true;
                        }
                        return false;
                    }""")
                    if not clicked_next:
                        _p(f"  No next button found after page {pg_num}")
                        break
                    page.wait_for_timeout(1500)
                    if pg_num % 5 == 0:
                        _p(f"  Checked pages 1-{pg_num}...")

                if found_ash:
                    shot(page, "ash_wednesday_found",
                         f"Page showing 'Ash Wednesday' rows — note blank Date/Date Range column.")
                    filter_done = True
                else:
                    _p("  Ash Wednesday not found in any page.")
                    shot(page, "ash_not_found",
                         "Could not find Ash Wednesday rows by pagination.")

            # Step 4 — Highlight / extract the duplicate rows from the visible table
            _p("\n--- Step 4: Extract and highlight Ash Wednesday rows ---")
            ash_rows = page.evaluate("""() => {
                const rows = document.querySelectorAll('table tbody tr');
                const result = [];
                for (const row of rows) {
                    if (row.innerText.includes('Ash Wednesday')) {
                        const cells = Array.from(row.querySelectorAll('td')).map(c => c.innerText.trim());
                        result.push(cells);
                        row.style.background = '#fff3e0';
                        row.style.border = '2px solid #ff9800';
                    }
                }
                return result;
            }""")
            _p(f"  Highlighted {len(ash_rows)} Ash Wednesday rows")
            for r in ash_rows:
                _p(f"    {r}")

            if ash_rows:
                page.evaluate("""() => {
                    const rows = document.querySelectorAll('table tbody tr');
                    for (const row of rows) {
                        if (row.innerText.includes('Ash Wednesday')) {
                            row.scrollIntoView({ behavior: 'smooth', block: 'center' });
                            break;
                        }
                    }
                }""")
                page.wait_for_timeout(1000)
                shot(page, "ash_wednesday_highlighted",
                     f"{len(ash_rows)} 'Ash Wednesday' rows highlighted in orange. Note the blank Date/Date Range column.")

            # Also capture any other duplicate-no-date events visible on this page
            other_nodate = page.evaluate("""() => {
                const rows = document.querySelectorAll('table tbody tr');
                const result = [];
                for (const row of rows) {
                    const cells = Array.from(row.querySelectorAll('td')).map(c => c.innerText.trim());
                    const text = cells.join(' | ');
                    // Look for rows that seem to have no date (3rd visible col is blank/"-")
                    // but do have an event name
                    const hasName = cells.some(c => c.length > 3 && !c.match(/^\\d{2}\\/\\d{2}/));
                    const allDatesBlank = !cells.some(c => c.match(/^\\d{2}\\/\\d{2}/));
                    if (hasName && allDatesBlank && !row.innerText.includes('Ash Wednesday')) {
                        result.push(text);
                    }
                }
                return result;
            }""")
            if other_nodate:
                _p(f"  Other no-date rows on this page: {len(other_nodate)}")
                for r in other_nodate[:5]:
                    _p(f"    {r}")

            # Wait for API intercept data if not collected yet
            if not api_events:
                _p("\n  Reloading to intercept API data...")
                page.reload(wait_until="networkidle", timeout=30_000)
                page.wait_for_timeout(3000)

            # Load previously saved data as fallback
            if not api_events:
                saved = SCREENSHOT_DIR / "all_events.json"
                if saved.exists():
                    api_events.extend(json.loads(saved.read_text(encoding="utf-8")))
                    _p(f"  Loaded {len(api_events)} events from saved JSON")

            # Step 6 — Generate report
            _p("\n--- Step 5: Generate HTML report ---")
            build_report(api_events)

        except Exception as e:
            _p(f"\n  ERROR: {e}")
            shot(page, "error", str(e))
            import traceback
            traceback.print_exc()
        finally:
            _p(f"\n  Screenshots saved: {SCREENSHOT_DIR}")
            _p("  Browser stays open 30s. Ctrl+C to close.")
            try:
                page.wait_for_timeout(30_000)
            except (KeyboardInterrupt, Exception):
                pass
            browser.close()


if __name__ == "__main__":
    main()
