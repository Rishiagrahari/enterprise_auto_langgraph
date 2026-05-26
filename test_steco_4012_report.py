"""
STECO-4012 Focused Test: Create a Marketing report, test export flow,
verify title image behavior when report is closed before saving.

Run:
    uv run test_steco_4012_report.py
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
    _fill_okta_email,
    _fill_okta_password,
    _select_push_notification,
    _wait_for_redirect_token,
    save_token,
    load_cached_token,
    OKTA_EMAIL,
    MFA_TIMEOUT,
)

SCREENSHOT_DIR = _here / "test_screenshots" / "steco4012"
SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)

TARGET_URL = "https://cscalendar-stage.warnerbros.com"
_step = 0


def _p(msg: str):
    try:
        print(msg)
    except UnicodeEncodeError:
        print(msg.encode("ascii", errors="replace").decode("ascii"))


def shot(page, name: str) -> str:
    global _step
    _step += 1
    fname = f"rpt_{_step:02d}_{name}.png"
    page.screenshot(path=str(SCREENSHOT_DIR / fname), full_page=False)
    _p(f"  [Screenshot {_step}] {fname}")
    return fname


def ensure_logged_in(page) -> str:
    _p("\n--- Authenticating ---")
    page.goto(TARGET_URL, wait_until="networkidle", timeout=60_000)
    time.sleep(2)

    if "/calendar" in page.url:
        _p("  Already authenticated.")
        return load_cached_token() or ""

    _p("  Okta login required...")
    _fill_okta_email(page)
    _fill_okta_password(page)
    page.wait_for_timeout(2000)
    _select_push_notification(page)
    _p(f"\n  >>> Approve Okta Verify push! <<<\n")
    token = _wait_for_redirect_token(page, target_url=TARGET_URL)
    save_token(token)
    page.wait_for_load_state("networkidle", timeout=30_000)
    page.wait_for_timeout(3000)
    _p(f"  Logged in: {page.url}")
    return token


def navigate_to_reporting(page):
    """Go to the Reporting page."""
    _p("\n--- Step 1: Navigate to Reporting ---")
    page.goto(f"{TARGET_URL}/reporting", wait_until="networkidle", timeout=30_000)
    page.wait_for_timeout(3000)
    shot(page, "reporting_page")
    _p(f"  On: {page.url}")

    # Check what tabs and buttons are available
    tabs = page.query_selector_all('[role="tab"], .tab, a[class*="tab"]')
    _p(f"  Tabs: {len(tabs)}")
    for t in tabs:
        _p(f"    Tab: {t.inner_text().strip()}")

    # Check for Shared Reports tab - might have existing reports
    try:
        shared_tab = page.wait_for_selector(
            'a:has-text("Shared Reports"), button:has-text("Shared Reports"), '
            '[role="tab"]:has-text("Shared")',
            timeout=3_000,
        )
        if shared_tab and shared_tab.is_visible():
            shared_tab.click()
            page.wait_for_timeout(2000)
            shot(page, "shared_reports_tab")
            _p("  Switched to Shared Reports tab.")

            # Check for existing reports
            report_items = page.evaluate("""() => {
                const items = document.querySelectorAll(
                    '[class*="report-item"], [class*="report-card"], '
                    + 'tr, .list-item, [class*="card"]'
                );
                return Array.from(items).filter(el => {
                    return el.offsetParent !== null && 
                           (el.innerText || '').trim().length > 3;
                }).slice(0, 20).map(el => el.innerText.trim().substring(0, 100));
            }""")
            _p(f"  Report items: {len(report_items)}")
            for item in report_items[:10]:
                _p(f"    {item}")
    except PwTimeout:
        pass

    # Go back to My Reports
    try:
        my_tab = page.wait_for_selector(
            'a:has-text("My Reports"), button:has-text("My Reports")',
            timeout=3_000,
        )
        if my_tab and my_tab.is_visible():
            my_tab.click()
            page.wait_for_timeout(1000)
    except PwTimeout:
        pass


def create_report(page):
    """Click + Create and explore the report creation flow."""
    _p("\n--- Step 2: Create a New Report ---")

    create_btn = None
    for sel in ['button:has-text("Create")', 'button:has-text("+ Create")', 'a:has-text("Create")']:
        try:
            btn = page.wait_for_selector(sel, timeout=3_000)
            if btn and btn.is_visible():
                create_btn = btn
                break
        except PwTimeout:
            continue

    if not create_btn:
        _p("  Create button not found!")
        return False

    _p("  Clicking Create...")
    shot(page, "before_create_click")
    create_btn.click()
    page.wait_for_timeout(3000)
    shot(page, "after_create_click")

    # Check what appeared - could be a dropdown, dialog, or new page
    current = page.url
    _p(f"  After click, URL: {current}")

    # Look for dropdown items (like "+ User" in user management)
    dropdown_items = page.query_selector_all(
        '.cdk-overlay-pane button, .cdk-overlay-pane a, '
        '.dropdown-menu a, .dropdown-menu button, '
        '[role="menu"] [role="menuitem"], '
        '.mat-menu-content button, .mat-menu-content a'
    )
    if dropdown_items:
        _p(f"  Dropdown items: {len(dropdown_items)}")
        for item in dropdown_items:
            text = item.inner_text().strip()
            _p(f"    Menu item: {text}")

    # Capture the full page state
    page_text = page.evaluate("""() => {
        const overlay = document.querySelector('.cdk-overlay-pane, [role="dialog"], .modal');
        if (overlay) return 'OVERLAY: ' + overlay.innerText.substring(0, 500);
        return 'PAGE: ' + document.body.innerText.substring(0, 1000);
    }""")
    _p(f"\n  Page content:\n{page_text[:1000]}")

    # Look for form fields
    fields = page.evaluate("""() => {
        const inputs = document.querySelectorAll(
            'input, select, textarea, mat-select, [role="combobox"]'
        );
        return Array.from(inputs).filter(el => el.offsetParent !== null).map(el => ({
            tag: el.tagName,
            type: el.type || '',
            placeholder: el.placeholder || '',
            label: el.getAttribute('aria-label') || el.getAttribute('formcontrolname') || '',
            value: el.value || '',
        }));
    }""")
    _p(f"\n  Form fields ({len(fields)}):")
    for f in fields:
        _p(f"    [{f['tag']} type={f['type']}] {f['label'] or f['placeholder']} = '{f['value']}'")

    shot(page, "report_creation_form")
    return True


def explore_report_type_selection(page):
    """Look for report type selection (Marketing, Sales, etc.)."""
    _p("\n--- Step 3: Explore Report Type / Template ---")

    type_selectors = [
        'mat-select', 'select', '[role="combobox"]', '[role="listbox"]',
        'mat-radio-button', 'input[type="radio"]',
        'button:has-text("Marketing")', 'button:has-text("Sales")',
        'a:has-text("Marketing")', 'a:has-text("Sales")',
        '[class*="report-type"]', '[class*="template"]',
    ]

    for sel in type_selectors:
        try:
            el = page.wait_for_selector(sel, timeout=2_000)
            if el and el.is_visible():
                text = el.inner_text().strip()[:50]
                _p(f"  Found type selector: '{text}' ({sel})")
                el.click()
                page.wait_for_timeout(1500)
                shot(page, "type_selector_opened")

                # Capture options
                options = page.query_selector_all(
                    'mat-option, option, [role="option"], '
                    '.cdk-overlay-pane [role="listbox"] *, '
                    '.mat-select-panel mat-option'
                )
                _p(f"  Options ({len(options)}):")
                for opt in options:
                    opt_text = opt.inner_text().strip()
                    _p(f"    Option: {opt_text}")

                    # If we find "Marketing", select it
                    if "marketing" in opt_text.lower():
                        _p(f"    --> Selecting Marketing!")
                        opt.click()
                        page.wait_for_timeout(1000)
                        shot(page, "marketing_selected")
                        return True

                # Close dropdown
                page.keyboard.press("Escape")
                page.wait_for_timeout(500)
                break
        except PwTimeout:
            continue

    # Also check for chips/tags/buttons representing report types
    all_elements = page.evaluate("""() => {
        return Array.from(document.querySelectorAll('*')).filter(el => {
            const text = (el.innerText || '').toLowerCase();
            return el.offsetParent !== null && (
                text.includes('marketing') || text.includes('report type') ||
                text.includes('template') || text.includes('export')
            ) && text.length < 200;
        }).slice(0, 10).map(el => ({
            tag: el.tagName,
            text: el.innerText.trim().substring(0, 80),
            cls: (el.className || '').toString().substring(0, 60),
        }));
    }""")

    _p(f"\n  Elements mentioning marketing/template/export ({len(all_elements)}):")
    for el in all_elements:
        _p(f"    [{el['tag']}] {el['text']} (class={el['cls']})")

    return False


def explore_report_config(page):
    """Explore the report configuration/builder interface."""
    _p("\n--- Step 4: Explore Report Config / Builder ---")

    # Take a full capture of whatever state we're in
    shot(page, "report_config_state")

    # Look for checkboxes, toggles, sections related to title image
    checkboxes = page.query_selector_all(
        'mat-checkbox, input[type="checkbox"], .mat-slide-toggle, [role="checkbox"]'
    )
    _p(f"  Checkboxes/toggles ({len(checkboxes)}):")
    for cb in checkboxes:
        label = cb.inner_text().strip()[:60]
        checked = cb.get_attribute("aria-checked") or ""
        _p(f"    [{checked}] {label}")

    # Look for image-related options
    image_options = page.query_selector_all(
        '*:has-text("image"), *:has-text("Image"), *:has-text("poster"), '
        '*:has-text("Poster"), *:has-text("one sheet"), *:has-text("One Sheet"), '
        '*:has-text("thumbnail")'
    )
    visible_img_opts = [el for el in image_options if el.is_visible()]
    _p(f"\n  Image-related elements ({len(visible_img_opts)}):")
    for el in visible_img_opts[:10]:
        _p(f"    [{el.evaluate('el => el.tagName')}] {el.inner_text().strip()[:60]}")

    # Look for export button
    export_btns = page.query_selector_all(
        'button:has-text("Export"), button:has-text("Download"), '
        'button:has-text("Save"), mat-icon:has-text("download"), '
        '[aria-label*="export"], [aria-label*="download"]'
    )
    _p(f"\n  Export/Save buttons ({len(export_btns)}):")
    for btn in export_btns:
        _p(f"    {btn.inner_text().strip()[:40]}")

    # Capture all visible buttons
    all_btns = page.evaluate("""() => {
        return Array.from(document.querySelectorAll('button, a[role="button"]'))
            .filter(el => el.offsetParent !== null)
            .map(el => ({
                text: el.innerText.trim().substring(0, 50),
                cls: (el.className || '').toString().substring(0, 60),
            }));
    }""")
    _p(f"\n  All visible buttons ({len(all_btns)}):")
    for btn in all_btns:
        _p(f"    {btn['text']}")


def test_export_flow(page):
    """Try to trigger the export flow and capture the behavior."""
    _p("\n--- Step 5: Test Export Flow ---")

    # Look for any save/export/download buttons
    for sel in [
        'button:has-text("Export")', 'button:has-text("Download")',
        'button:has-text("Save")', 'button:has-text("Generate")',
        'button:has-text("Run")', '[aria-label*="download"]',
        'mat-icon:has-text("file_download")', 'mat-icon:has-text("download")',
    ]:
        try:
            btn = page.wait_for_selector(sel, timeout=2_000)
            if btn and btn.is_visible():
                text = btn.inner_text().strip()[:30]
                _p(f"  Found: '{text}' ({sel})")
                shot(page, f"export_btn_{text.replace(' ','_')[:15]}")
        except PwTimeout:
            continue

    shot(page, "export_flow_final")


def main():
    _p("""
+----------------------------------------------------------+
|  STECO-4012: Title image missing in exported Marketing   |
|              report if closed before saving               |
|  Environment: STAGE                                      |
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
            navigate_to_reporting(page)
            report_created = create_report(page)
            if report_created:
                explore_report_type_selection(page)
                explore_report_config(page)
                test_export_flow(page)

        except Exception as e:
            _p(f"\n  ERROR: {e}")
            shot(page, "error_state")
            import traceback
            traceback.print_exc()
        finally:
            _p(f"\n  Screenshots saved to: {SCREENSHOT_DIR}")
            _p(f"  Total screenshots: {_step}")
            _p("\n  Browser stays open 120s for manual inspection. Ctrl+C to close.")
            try:
                page.wait_for_timeout(120_000)
            except (KeyboardInterrupt, Exception):
                pass
            browser.close()


if __name__ == "__main__":
    main()
