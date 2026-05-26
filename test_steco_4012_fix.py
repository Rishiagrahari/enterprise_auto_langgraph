"""
STECO-4012 Fixed: Click the New Report card properly, then explore Marketing report builder.

Run:
    uv run test_steco_4012_fix.py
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
    fname = f"fix_{_step:02d}_{name}.png"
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


def dump_state(page, label=""):
    """Dump overlay or page text + all clickable elements."""
    text = page.evaluate("""() => {
        const overlay = document.querySelector(
            '.cdk-overlay-pane, [role="dialog"], .modal, [class*="modal"]'
        );
        return (overlay || document.body).innerText.substring(0, 2000);
    }""")
    _p(f"\n  [{label}] Text:\n{text[:1200]}")

    clickable = page.evaluate("""() => {
        return Array.from(document.querySelectorAll('*'))
            .filter(el => {
                if (!el.offsetParent) return false;
                const style = window.getComputedStyle(el);
                return style.cursor === 'pointer' || el.tagName === 'BUTTON' || 
                       el.tagName === 'A' || el.onclick || el.getAttribute('click') ||
                       el.getAttribute('routerLink') || el.getAttribute('ng-click');
            })
            .map(el => ({
                tag: el.tagName.toLowerCase(),
                text: (el.innerText || '').trim().substring(0, 60),
                cls: (el.className || '').toString().substring(0, 80),
            }))
            .filter(el => el.text.length > 0 && el.text.length < 100);
    }""")
    _p(f"  [{label}] Clickable ({len(clickable)}):")
    for c in clickable[:30]:
        _p(f"    <{c['tag']}> {c['text'][:50]}  class={c['cls'][:50]}")


def main():
    _p("""
+----------------------------------------------------------+
|  STECO-4012 Fixed: New Report -> Marketing -> Export      |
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
            _p("\n--- Step 1: Navigate to /reporting ---")
            page.goto(f"{TARGET_URL}/reporting", wait_until="networkidle", timeout=30_000)
            page.wait_for_timeout(2000)
            shot(page, "reporting_page")

            # Step 2: Click + Create
            _p("\n--- Step 2: Click + Create ---")
            page.click('button:has-text("Create")')
            page.wait_for_timeout(2000)
            shot(page, "modal_select_report_type")
            dump_state(page, "Modal open")

            # Step 3: Click "New Report" card using multiple strategies
            _p("\n--- Step 3: Click 'New Report' card ---")

            clicked = False
            strategies = [
                # Strategy 1: Click by visible text (Playwright's text selector)
                lambda: page.locator("text=New Report").first.click(),
                # Strategy 2: Click the card that contains "Start from scratch"
                lambda: page.locator("text=Start from scratch").click(),
                # Strategy 3: Click using getByText
                lambda: page.get_by_text("New Report", exact=False).first.click(),
                # Strategy 4: Direct JS click on element containing "New Report"
                lambda: page.evaluate("""() => {
                    const els = document.querySelectorAll('*');
                    for (const el of els) {
                        const text = (el.innerText || '').trim();
                        if (text === 'New Report\\nStart from scratch' || text === 'New Report') {
                            if (el.offsetParent && el.click) {
                                el.click();
                                return true;
                            }
                        }
                    }
                    return false;
                }"""),
                # Strategy 5: Find the card container by class and click
                lambda: page.evaluate("""() => {
                    const cards = document.querySelectorAll('[class*="card"], [class*="option"], [class*="type"]');
                    for (const card of cards) {
                        if ((card.innerText || '').includes('New Report')) {
                            card.click();
                            return true;
                        }
                    }
                    return false;
                }"""),
                # Strategy 6: Click the first non-"Replicate" clickable thing in the modal
                lambda: page.evaluate("""() => {
                    const modal = document.querySelector('[class*="modal"], .cdk-overlay-pane');
                    if (!modal) return false;
                    const clickables = modal.querySelectorAll('[class*="cursor-pointer"], [role="button"], button, a, div[click]');
                    for (const el of clickables) {
                        if ((el.innerText || '').includes('New Report')) {
                            el.click();
                            return true;
                        }
                    }
                    // Try all divs with pointer cursor
                    const allEls = modal.querySelectorAll('*');
                    for (const el of allEls) {
                        const style = window.getComputedStyle(el);
                        if (style.cursor === 'pointer' && (el.innerText || '').includes('New Report')) {
                            el.click();
                            return true;
                        }
                    }
                    return false;
                }"""),
            ]

            for i, strategy in enumerate(strategies):
                try:
                    _p(f"  Trying strategy {i+1}...")
                    result = strategy()
                    page.wait_for_timeout(3000)

                    # Check if modal changed / closed
                    current_text = page.evaluate("""() => {
                        const modal = document.querySelector('[class*="modal"], .cdk-overlay-pane');
                        return modal ? modal.innerText.substring(0, 200) : 'NO_MODAL';
                    }""")

                    if "Select Report Type" not in current_text:
                        _p(f"  Strategy {i+1} worked! Modal changed.")
                        clicked = True
                        break
                    else:
                        _p(f"  Strategy {i+1}: modal still showing same content.")
                except Exception as e:
                    _p(f"  Strategy {i+1} failed: {e}")

            shot(page, "after_new_report_click")
            _p(f"  URL now: {page.url}")

            if not clicked:
                _p("  WARNING: Could not click New Report card. Dumping modal DOM...")
                modal_html = page.evaluate("""() => {
                    const modal = document.querySelector(
                        '.cdk-overlay-pane, [role="dialog"], [class*="modal"]'
                    );
                    return modal ? modal.innerHTML.substring(0, 3000) : 'NO MODAL';
                }""")
                (SCREENSHOT_DIR / "modal_dom.html").write_text(modal_html, encoding="utf-8")
                _p(f"  Saved modal HTML to modal_dom.html")

            dump_state(page, "After New Report click")

            # Step 4: Explore whatever came next
            _p("\n--- Step 4: Explore next screen ---")
            page.wait_for_timeout(2000)
            shot(page, "next_screen")

            # Look for report type dropdown/selection (Marketing, Sales, etc.)
            dropdowns = page.query_selector_all('mat-select, select, [role="combobox"], [role="listbox"]')
            _p(f"  Dropdowns found: {len(dropdowns)}")
            for dd in dropdowns:
                if dd.is_visible():
                    _p(f"    Dropdown: {dd.inner_text().strip()[:40]}")
                    dd.click()
                    page.wait_for_timeout(1500)
                    shot(page, "dropdown_open")

                    opts = page.query_selector_all('mat-option, [role="option"]')
                    for o in opts:
                        t = o.inner_text().strip()
                        _p(f"      Option: {t}")
                        if "marketing" in t.lower():
                            o.click()
                            page.wait_for_timeout(1000)
                            _p(f"    Selected Marketing!")
                            shot(page, "marketing_selected")
                            break
                    break

            # Look for all form inputs
            fields = page.evaluate("""() => {
                return Array.from(document.querySelectorAll('input, textarea, mat-select, select'))
                    .filter(el => el.offsetParent !== null)
                    .map(el => ({
                        tag: el.tagName, type: el.type || '',
                        ph: el.placeholder || '',
                        fc: el.getAttribute('formcontrolname') || '',
                        val: el.value || '',
                    }));
            }""")
            _p(f"\n  Form fields ({len(fields)}):")
            for f in fields:
                _p(f"    {f['tag']}[{f['type']}] fc={f['fc']} ph={f['ph']} val={f['val']}")

            # Fill report name if present
            for sel in ['input[formcontrolname="reportName"]', 'input[formcontrolname="name"]',
                        'input[placeholder*="name" i]', 'input[placeholder*="report" i]', 'input[type="text"]']:
                try:
                    el = page.wait_for_selector(sel, timeout=2_000)
                    if el and el.is_visible():
                        el.fill("STECO-4012 Test Report")
                        _p(f"  Filled name: {sel}")
                        break
                except PwTimeout:
                    continue

            shot(page, "form_state")

            # Step 5: Click through any next/continue/save/add buttons
            _p("\n--- Step 5: Navigate through builder ---")
            for sel in [
                'button:has-text("Next")', 'button:has-text("Continue")',
                'button:has-text("Add")', 'button:has-text("Select")',
                'button:has-text("Save")', 'button:has-text("Create")',
                'button:has-text("Generate")', 'button:has-text("Export")',
                'button:has-text("Download")',
            ]:
                try:
                    el = page.wait_for_selector(sel, timeout=2_000)
                    if el and el.is_visible():
                        t = el.inner_text().strip()[:30]
                        _p(f"  Clicking: '{t}'")
                        el.click()
                        page.wait_for_timeout(3000)
                        shot(page, f"clicked_{t.replace(' ', '_')[:15]}")
                        dump_state(page, f"After '{t}'")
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
            _p("\n  Browser open 120s. Ctrl+C to close.")
            try:
                page.wait_for_timeout(120_000)
            except (KeyboardInterrupt, Exception):
                pass
            browser.close()


if __name__ == "__main__":
    main()
