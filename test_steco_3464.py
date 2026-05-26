"""
STECO-3464 Test Script: Email user when CSC account is created for them.

Logs into CSC stage via Okta (same browser session), then navigates the UI
to explore and capture screenshots. Auth uses okta_auth.py helper functions
so the browser session stays alive for screenshots.

Run:
    uv run test_steco_3464.py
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

# Import the internal helpers from okta_auth — they all work on a page object
from okta_auth import (
    _fill_okta_email,
    _fill_okta_password,
    _select_push_notification,
    _wait_for_redirect_token,
    save_token,
    load_cached_token,
    is_token_valid,
    OKTA_EMAIL,
    OKTA_PASSWORD,
    MFA_TIMEOUT,
    TOKEN_CACHE_FILE,
)

SCREENSHOT_DIR = _here / "test_screenshots"
SCREENSHOT_DIR.mkdir(exist_ok=True)

TARGET_URL = "https://cscalendar-stage.warnerbros.com"
_step = 0


def _p(msg: str):
    """Print safely on Windows cp1252."""
    try:
        print(msg)
    except UnicodeEncodeError:
        print(msg.encode("ascii", errors="replace").decode("ascii"))


def shot(page, name: str) -> str:
    global _step
    _step += 1
    fname = f"step{_step:02d}_{name}.png"
    page.screenshot(path=str(SCREENSHOT_DIR / fname), full_page=True)
    _p(f"  [Screenshot {_step}] {fname}")
    return fname


def login_in_browser(page) -> str:
    """
    Do the full Okta login inside the given Playwright page,
    reusing okta_auth helper functions. Returns the JWT token.
    The page stays logged in for further navigation.
    """
    _p("\n--- Step 1: Okta Login (in-browser) ---")
    _p(f"  Target : {TARGET_URL}")
    _p(f"  Email  : {OKTA_EMAIL}")

    # Navigate to CSC -> redirects to Okta
    page.goto(TARGET_URL, wait_until="networkidle", timeout=60_000)
    _p(f"  Landed on: {page.url}")
    shot(page, "01_initial_okta_page")

    # Fill email
    _p("  Filling Okta email...")
    _fill_okta_email(page)
    shot(page, "02_email_filled")

    # Fill password
    _p("  Filling Okta password...")
    _fill_okta_password(page)
    page.wait_for_timeout(2000)
    shot(page, "03_password_filled")

    # Select Push if MFA method screen appears
    _select_push_notification(page)
    shot(page, "04_mfa_push_sent")

    # Wait for 2FA approval
    _p(f"\n  >>> Approve the Okta Verify push on your phone! (up to {MFA_TIMEOUT}s) <<<\n")
    token = _wait_for_redirect_token(page, target_url=TARGET_URL)
    _p(f"  Token captured! (first 50 chars): {token[:50]}...")

    # Save token to cache for future runs
    save_token(token)

    # Wait for the app to fully load after redirect
    page.wait_for_load_state("networkidle", timeout=30_000)
    page.wait_for_timeout(3000)
    shot(page, "05_logged_in_landing")
    _p(f"  Now on: {page.url}")

    return token


def navigate_calendar(page):
    """Navigate to the calendar view and capture it."""
    _p("\n--- Step 2: Calendar View ---")
    page.goto(f"{TARGET_URL}/calendar", wait_until="networkidle", timeout=30_000)
    page.wait_for_timeout(3000)
    shot(page, "06_calendar_view")
    _p(f"  On: {page.url}")


def explore_navigation(page):
    """Explore all navigation elements and menus."""
    _p("\n--- Step 3: Explore Navigation ---")

    elements = page.evaluate("""() => {
        const els = document.querySelectorAll(
            'a, button, [role="menuitem"], [role="tab"], .mat-tab-label, '
            + '.nav-link, .menu-item, [class*="nav"], [class*="menu"]'
        );
        return Array.from(els).map(el => ({
            tag: el.tagName,
            text: (el.innerText || '').trim().substring(0, 80),
            href: el.href || '',
            cls: (el.className || '').toString().substring(0, 80),
            visible: el.offsetParent !== null,
        })).filter(l => l.visible && l.text && l.text.length > 0);
    }""")

    _p(f"\n  Visible interactive elements ({len(elements)}):")
    for el in elements[:50]:
        href = f" -> {el['href']}" if el['href'] else ""
        _p(f"    [{el['tag']}] {el['text']}{href}")

    # Try clicking on profile/settings/admin triggers
    triggers = [
        '[class*="profile"]', '[class*="avatar"]', '[class*="user-icon"]',
        '[class*="settings"]', '[class*="admin"]',
        'button:has-text("Admin")', 'button:has-text("Settings")',
        'a:has-text("Admin")', 'a:has-text("Settings")',
        'mat-icon:has-text("settings")', 'mat-icon:has-text("person")',
        '.user-menu', '.profile-menu', '.header-actions button',
        '[matMenuTriggerFor]', '.mat-menu-trigger',
    ]
    for sel in triggers:
        try:
            el = page.wait_for_selector(sel, timeout=1_000)
            if el and el.is_visible():
                _p(f"  Clicking menu trigger: {sel}")
                el.click()
                page.wait_for_timeout(1500)
                shot(page, "07_menu_opened")

                # Capture dropdown items
                items = page.query_selector_all(
                    '.mat-menu-content button, .dropdown-menu a, '
                    '[role="menu"] [role="menuitem"], .cdk-overlay-pane button, '
                    '.cdk-overlay-pane a'
                )
                for item in items:
                    try:
                        t = item.inner_text().strip()
                        if t:
                            _p(f"    Menu item: {t}")
                    except Exception:
                        pass

                # Close menu by pressing Escape
                page.keyboard.press("Escape")
                page.wait_for_timeout(500)
                break
        except PwTimeout:
            continue

    shot(page, "08_after_nav_exploration")


def explore_admin_paths(page):
    """Try potential admin/user management URL paths."""
    _p("\n--- Step 4: Try Admin / User Management Paths ---")

    paths = [
        "/admin", "/users", "/user-management", "/settings",
        "/admin/users", "/manage", "/accounts", "/profile",
    ]

    for path in paths:
        url = f"{TARGET_URL}{path}"
        _p(f"  Trying: {url}")
        try:
            page.goto(url, wait_until="networkidle", timeout=15_000)
            page.wait_for_timeout(2000)
            _p(f"    -> {page.url}")
            # If we landed somewhere interesting (not just redirected back to /calendar)
            if path.lstrip("/") in page.url and "login" not in page.url.lower():
                shot(page, f"09_path{path.replace('/', '_')}")
        except Exception as e:
            _p(f"    Error: {e}")

    # Go back to calendar
    page.goto(f"{TARGET_URL}/calendar", wait_until="networkidle", timeout=30_000)
    page.wait_for_timeout(2000)


def test_user_api(token: str):
    """Call CSC API endpoints related to user/accounts/email."""
    _p("\n--- Step 5: Test User/Email API Endpoints ---")

    import requests as http_req

    api = "https://cscalendar-api-stage.warnerbros.com"
    headers = {
        "Authorization": token,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }

    tests = [
        ("GET", "/user/profile", None),
        ("GET", "/streaming-partner-email", None),
        ("GET", "/filter", None),
        ("GET", "/calendar-view", None),
    ]

    results = {}
    for method, path, body in tests:
        url = f"{api}{path}"
        _p(f"\n  {method} {url}")
        try:
            resp = http_req.request(method, url, headers=headers, json=body, timeout=15)
            _p(f"    Status: {resp.status_code}")
            ct = resp.headers.get("content-type", "")
            if "json" in ct and resp.status_code == 200:
                data = resp.json()
                preview = json.dumps(data, indent=2, default=str)[:500]
                _p(f"    Response:\n{preview}")
                results[path] = data
            else:
                _p(f"    Body: {resp.text[:300]}")
                results[path] = {"status": resp.status_code, "body": resp.text[:300]}
        except Exception as e:
            _p(f"    Error: {e}")
            results[path] = {"error": str(e)}

    # Save for HTML report
    (SCREENSHOT_DIR / "api_results.json").write_text(
        json.dumps(results, indent=2, default=str), encoding="utf-8"
    )
    return results


def capture_dom(page):
    """Save the page DOM tree for reference."""
    _p("\n--- Step 6: Capture Page Structure ---")
    page.goto(f"{TARGET_URL}/calendar", wait_until="networkidle", timeout=30_000)
    page.wait_for_timeout(2000)

    dom = page.evaluate("""() => {
        function w(el, d) {
            if (d > 5 || !el || !el.tagName) return '';
            const t = el.tagName.toLowerCase();
            const id = el.id ? ' id="'+el.id+'"' : '';
            const c = el.className && typeof el.className === 'string'
                ? ' class="'+el.className.trim().substring(0,60)+'"' : '';
            const txt = el.childNodes.length===1 && el.childNodes[0].nodeType===3
                ? ' '+el.textContent.trim().substring(0,40) : '';
            let o = '  '.repeat(d)+'<'+t+id+c+'>'+txt+'\\n';
            for (const ch of el.children||[]) o += w(ch, d+1);
            return o;
        }
        return w(document.body, 0);
    }""")

    outfile = SCREENSHOT_DIR / "page_structure.txt"
    outfile.write_text(dom[:100000], encoding="utf-8")
    _p(f"  Saved to {outfile}")
    shot(page, "10_final_state")


def main():
    _p("""
+----------------------------------------------------------+
|  STECO-3464 Test: Email on CSC Account Creation          |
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
            # Step 1: Login via Okta (in this same browser session)
            token = login_in_browser(page)

            # Steps 2-6: Navigate and screenshot (browser is authenticated)
            navigate_calendar(page)
            explore_navigation(page)
            explore_admin_paths(page)
            test_user_api(token)
            capture_dom(page)

        except Exception as e:
            _p(f"\n  ERROR: {e}")
            shot(page, "error_state")
            import traceback
            traceback.print_exc()
        finally:
            _p(f"\n  Screenshots saved to: {SCREENSHOT_DIR}")
            _p(f"  Total screenshots: {_step}")
            _p("\n  Browser stays open 30s for manual inspection. Ctrl+C to close.")
            try:
                page.wait_for_timeout(30_000)
            except (KeyboardInterrupt, Exception):
                pass
            browser.close()


if __name__ == "__main__":
    main()
