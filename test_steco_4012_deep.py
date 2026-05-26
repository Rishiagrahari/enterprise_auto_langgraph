"""
STECO-4012 Deep Test: Click through New Report -> Marketing -> configure -> export.

Run:
    uv run test_steco_4012_deep.py
"""

import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright, TimeoutError as PwTimeout

load_dotenv()

_here = Path(__file__).resolve().parent
sys.path.insert(0, str(_here / "src" / "agent"))

from okta_auth import (
    _fill_okta_email, _fill_okta_password, _select_push_notification,
    _wait_for_redirect_token, save_token, load_cached_token, OKTA_EMAIL, MFA_TIMEOUT,
)

SCREENSHOT_DIR = _here / "test_screenshots" / "steco4012"
SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)

TARGET_URL = "https://cscalendar-stage.warnerbros.com"
_step = 0


def _p(msg):
    try:
        print(msg)
    except UnicodeEncodeError:
        print(msg.encode("ascii", errors="replace").decode("ascii"))


def shot(page, name):
    global _step
    _step += 1
    fname = f"deep_{_step:02d}_{name}.png"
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


def dump_visible_state(page, label=""):
    """Helper: dump all visible text and interactive elements."""
    text = page.evaluate("""() => {
        const overlay = document.querySelector(
            '.cdk-overlay-pane, [role="dialog"], .modal, .tm-base-modal-panel'
        );
        const target = overlay || document.body;
        return target.innerText.substring(0, 2000);
    }""")
    _p(f"\n  [{label}] Page text:\n{text[:1500]}")

    btns = page.evaluate("""() => {
        return Array.from(document.querySelectorAll('button, a, [role="button"], [role="option"]'))
            .filter(el => el.offsetParent !== null && (el.innerText||'').trim().length > 0)
            .map(el => el.innerText.trim().substring(0, 60));
    }""")
    _p(f"\n  [{label}] Buttons ({len(btns)}):")
    for b in btns:
        _p(f"    - {b}")

    fields = page.evaluate("""() => {
        return Array.from(document.querySelectorAll('input, select, textarea, mat-select'))
            .filter(el => el.offsetParent !== null)
            .map(el => ({
                tag: el.tagName, type: el.type || '',
                ph: el.placeholder || '', label: el.getAttribute('formcontrolname') || '',
                val: el.value || '',
            }));
    }""")
    if fields:
        _p(f"\n  [{label}] Form fields ({len(fields)}):")
        for f in fields:
            _p(f"    {f['tag']}[{f['type']}] {f['label'] or f['ph']} = '{f['val']}'")


def main():
    _p("""
+----------------------------------------------------------+
|  STECO-4012 Deep: New Report -> Marketing -> Export       |
|  Environment: STAGE                                      |
+----------------------------------------------------------+
    """)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False, slow_mo=300)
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

            # Step 1: Go to Reporting
            _p("\n--- Step 1: Navigate to Reporting ---")
            page.goto(f"{TARGET_URL}/reporting", wait_until="networkidle", timeout=30_000)
            page.wait_for_timeout(2000)
            shot(page, "reporting_page")

            # Step 2: Click + Create
            _p("\n--- Step 2: Click + Create ---")
            page.click('button:has-text("Create")')
            page.wait_for_timeout(2000)
            shot(page, "select_report_type_modal")

            # Step 3: Click "New Report"
            _p("\n--- Step 3: Click 'New Report' ---")
            page.click('button:has-text("New Report"), div:has-text("New Report")')
            page.wait_for_timeout(3000)
            shot(page, "after_new_report")
            dump_visible_state(page, "After New Report")

            # Step 4: Look for report type (Marketing) and interact
            _p("\n--- Step 4: Select Report Type (Marketing) ---")
            page.wait_for_timeout(2000)

            # Try clicking any dropdown/select for report type
            for sel in [
                'mat-select', 'select', '[role="combobox"]',
                '[formcontrolname*="type"]', '[formcontrolname*="reportType"]',
                'button:has-text("Select")',
            ]:
                try:
                    el = page.wait_for_selector(sel, timeout=2_000)
                    if el and el.is_visible():
                        _p(f"  Found selector: {sel}")
                        el.click()
                        page.wait_for_timeout(1500)
                        shot(page, "type_dropdown_open")

                        opts = page.query_selector_all('mat-option, option, [role="option"]')
                        _p(f"  Options: {len(opts)}")
                        for o in opts:
                            t = o.inner_text().strip()
                            _p(f"    - {t}")
                            if "marketing" in t.lower():
                                o.click()
                                page.wait_for_timeout(1000)
                                _p(f"  Selected: {t}")
                                shot(page, "marketing_selected")
                                break
                        break
                except PwTimeout:
                    continue

            shot(page, "after_type_selection")
            dump_visible_state(page, "After Type Selection")

            # Step 5: Fill report name if field exists
            _p("\n--- Step 5: Fill Report Name ---")
            for sel in [
                'input[formcontrolname="reportName"]',
                'input[formcontrolname="name"]',
                'input[placeholder*="Report"]',
                'input[placeholder*="Name"]',
                'input[placeholder*="name"]',
                'input[type="text"]',
            ]:
                try:
                    el = page.wait_for_selector(sel, timeout=2_000)
                    if el and el.is_visible():
                        el.fill("STECO-4012 Marketing Test Report")
                        _p(f"  Filled report name: {sel}")
                        shot(page, "name_filled")
                        break
                except PwTimeout:
                    continue

            # Step 6: Look for title selection / image options
            _p("\n--- Step 6: Look for Title / Image Options ---")
            page.wait_for_timeout(2000)
            shot(page, "report_builder")
            dump_visible_state(page, "Report Builder")

            # Try to find and interact with title/content selectors
            for sel in [
                'button:has-text("Add")', 'button:has-text("Select")',
                'button:has-text("Title")', 'button:has-text("Choose")',
                'button:has-text("Next")', 'button:has-text("Continue")',
                '[class*="title-select"]', '[class*="add-title"]',
            ]:
                try:
                    el = page.wait_for_selector(sel, timeout=1_500)
                    if el and el.is_visible():
                        t = el.inner_text().strip()[:30]
                        _p(f"  Found: '{t}' ({sel})")
                        shot(page, f"action_{t.replace(' ','_')[:15]}")
                        el.click()
                        page.wait_for_timeout(2000)
                        shot(page, f"after_{t.replace(' ','_')[:15]}")
                        dump_visible_state(page, f"After '{t}'")
                except PwTimeout:
                    continue

            # Step 7: Look for export/download
            _p("\n--- Step 7: Export Options ---")
            for sel in [
                'button:has-text("Export")', 'button:has-text("Download")',
                'button:has-text("Save")', 'button:has-text("Generate")',
                '[aria-label*="export"]', '[aria-label*="download"]',
                'mat-icon:has-text("download")',
            ]:
                try:
                    el = page.wait_for_selector(sel, timeout=1_500)
                    if el and el.is_visible():
                        t = el.inner_text().strip()[:30]
                        _p(f"  Found export button: '{t}'")
                        shot(page, f"export_{t.replace(' ','_')[:15]}")
                except PwTimeout:
                    continue

            shot(page, "final_state")

        except Exception as e:
            _p(f"\n  ERROR: {e}")
            shot(page, "error_state")
            import traceback
            traceback.print_exc()
        finally:
            _p(f"\n  Screenshots: {SCREENSHOT_DIR}")
            _p(f"  Total: {_step}")
            _p("\n  Browser open 120s for inspection. Ctrl+C to close.")
            try:
                page.wait_for_timeout(120_000)
            except (KeyboardInterrupt, Exception):
                pass
            browser.close()


if __name__ == "__main__":
    main()
