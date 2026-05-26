"""
API Endpoint Recorder for WB CSC Calendar.

HOW IT WORKS:
    1. Authenticates via Okta (reuses login flow from okta_auth.py)
    2. Keeps the browser OPEN after login
    3. Attaches network listeners — every background API call (XHR/fetch)
       the site makes gets captured automatically
    4. You browse the site normally for 5-10 minutes
    5. Press Ctrl+C in terminal OR close the browser window when done
       → captured endpoints saved to api_registry.json

WHY FILTER BY RESOURCE TYPE (not URL path):
    Modern SPAs fire hidden fetch/XHR requests to load data. These are
    distinct from page navigations, images, and script loads. Playwright
    labels each request with a resource_type — "xhr" and "fetch" are the
    ones we want. This catches all API calls regardless of their path.

Run:
    uv run src/agent/api_recorder.py
"""

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout

load_dotenv()

# ── Config ────────────────────────────────────────────────────────────────────

TARGET_URL    = os.getenv("TARGET_URL", "https://cscalendar-stage.warnerbros.com")
OKTA_EMAIL    = os.getenv("OKTA_EMAIL", "")
OKTA_PASSWORD = os.getenv("OKTA_PASSWORD", "")
MFA_TIMEOUT   = int(os.getenv("MFA_TIMEOUT", "120"))
REGISTRY_FILE = Path("api_registry.json")

# Extract just the hostname for domain filtering, e.g. "cscalendar-stage.warnerbros.com"
_TARGET_HOST  = TARGET_URL.split("//")[1].split("/")[0]

# ── Captured data store ───────────────────────────────────────────────────────

# Key = "METHOD /path" — deduplicates the same endpoint called multiple times
captured: dict[str, dict] = {}

# Flag so we only save once even if both Ctrl+C and browser-close fire
_saved = False


# ── Helpers ───────────────────────────────────────────────────────────────────

def should_capture(request) -> bool:
    """
    Return True if this request is a background API call worth capturing.

    We check TWO things:
      1. resource_type is "xhr" or "fetch"  ← background JS API call
      2. URL is on our target domain         ← not a third-party CDN
    """
    if request.resource_type not in ("xhr", "fetch"):
        return False

    parsed = urlparse(request.url)
    if _TARGET_HOST not in parsed.netloc:
        return False

    return True


def parse_url_parts(url: str) -> dict:
    """Break a URL into path and query params dict."""
    parsed = urlparse(url)
    params = {k: v[0] if len(v) == 1 else v
              for k, v in parse_qs(parsed.query).items()}
    return {"path": parsed.path, "query_params": params}


def on_request(request) -> None:
    """
    Fired by Playwright for every network request.
    Filters to XHR/fetch calls on the target domain and records them.
    """
    if not should_capture(request):
        return

    url = request.url
    parts = parse_url_parts(url)
    key = f"{request.method} {parts['path']}"

    if key not in captured:
        captured[key] = {
            "method": request.method,
            "path": parts["path"],
            "full_url_example": url,
            "query_params_seen": parts["query_params"],
            "post_body_example": None,
            "response_status": None,
            "response_preview": None,
            "first_seen": datetime.now(timezone.utc).isoformat(),
            "hit_count": 0,
        }
        qs = f"  ?{parts['query_params']}" if parts["query_params"] else ""
        print(f"  [NEW]  {request.method:<6} {parts['path']}{qs}", flush=True)
    else:
        print(f"  [+{captured[key]['hit_count']+1:02d}]  {request.method:<6} {parts['path']}", flush=True)

    captured[key]["hit_count"] += 1

    # Capture POST/PUT/PATCH body if present
    if request.method in ("POST", "PUT", "PATCH"):
        try:
            body = request.post_data
            if body:
                try:
                    captured[key]["post_body_example"] = json.loads(body)
                except json.JSONDecodeError:
                    captured[key]["post_body_example"] = body
        except Exception:
            pass


def on_response(response) -> None:
    """
    Fired by Playwright for every response.
    Captures the status code and a preview of the JSON body.
    """
    if not should_capture(response.request):
        return

    url = response.url
    parts = parse_url_parts(url)
    key = f"{response.request.method} {parts['path']}"

    if key not in captured:
        return

    captured[key]["response_status"] = response.status

    content_type = response.headers.get("content-type", "")
    if "json" in content_type:
        try:
            body = response.json()
            captured[key]["response_preview"] = _truncate_response(body)
        except Exception:
            pass


def _truncate_response(obj, max_items: int = 2):
    """Recursively truncate lists to keep the registry file readable."""
    if isinstance(obj, list):
        truncated = [_truncate_response(i, max_items) for i in obj[:max_items]]
        if len(obj) > max_items:
            truncated.append(f"... ({len(obj) - max_items} more items)")
        return truncated
    if isinstance(obj, dict):
        return {k: _truncate_response(v, max_items) for k, v in obj.items()}
    return obj


# ── Save registry ─────────────────────────────────────────────────────────────

def save_registry() -> None:
    """Write captured endpoints to api_registry.json. Safe to call twice."""
    global _saved
    if _saved:
        return
    _saved = True

    registry = {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "target_url": TARGET_URL,
        "total_endpoints": len(captured),
        "endpoints": list(captured.values()),
    }
    REGISTRY_FILE.write_text(json.dumps(registry, indent=2))

    print(f"\n{'='*60}")
    print(f"  Saved {len(captured)} endpoints to {REGISTRY_FILE}")
    print(f"{'='*60}")
    for entry in captured.values():
        status = entry["response_status"] or "?"
        print(f"  {entry['method']:<6} {entry['path']:<50} [{status}]  (hit {entry['hit_count']}x)")


# ── Okta login — keeps browser open after success ─────────────────────────────

def _wait_for_any_selector(page, selectors: list, timeout: int = 10_000):
    for selector in selectors:
        try:
            el = page.wait_for_selector(selector, timeout=timeout // len(selectors))
            if el and el.is_visible():
                return el
        except PlaywrightTimeout:
            continue
    return None


def login_and_stay(page) -> str:
    """Log in via Okta MFA and return the access token. Browser stays open."""
    print(f"\n{'='*60}")
    print("  Step 1/3 — Logging in via Okta...")
    print(f"{'='*60}")

    page.goto(TARGET_URL, wait_until="networkidle", timeout=30_000)

    # Fill email
    email_input = _wait_for_any_selector(page, [
        'input[name="identifier"]', 'input[name="username"]',
        'input[id="okta-signin-username"]', 'input[type="email"]',
    ])
    if email_input:
        email_input.fill(OKTA_EMAIL)
        next_btn = _wait_for_any_selector(page, [
            'input[type="submit"]', 'button:has-text("Next")',
            'button:has-text("Sign In")', '#okta-signin-submit',
        ], timeout=5_000)
        if next_btn:
            next_btn.click()
            page.wait_for_timeout(2000)

    # Fill password
    pwd_input = _wait_for_any_selector(page, [
        'input[name="credentials.passcode"]', 'input[name="password"]',
        'input[id="okta-signin-password"]', 'input[type="password"]',
    ])
    if pwd_input:
        pwd_input.fill(OKTA_PASSWORD)
        submit_btn = _wait_for_any_selector(page, [
            'input[type="submit"]', 'button:has-text("Verify")',
            'button:has-text("Sign in")', '#okta-signin-submit',
        ], timeout=5_000)
        if submit_btn:
            submit_btn.click()
        page.wait_for_timeout(2000)

    # Select push notification if MFA method screen appears
    push_btn = _wait_for_any_selector(page, [
        'a[aria-label*="push notification"]',
        'a[aria-label*="Push notification"]',
        'a.select-factor[aria-label*="push"]',
        'div[data-se="okta_verify-push"] button',
    ], timeout=10_000)
    if push_btn:
        print("  Selecting Push Notification...")
        push_btn.click()
        page.wait_for_timeout(1500)

    # Wait for redirect after push approval
    print(f"\n  >>> Approve the push on your phone (up to {MFA_TIMEOUT}s) <<<\n")
    deadline = time.time() + MFA_TIMEOUT
    while time.time() < deadline:
        url = page.url
        parsed = urlparse(url)
        params = parse_qs(parsed.query)
        token = params.get("accessToken", [None])[0]
        if not token and parsed.fragment:
            token = parse_qs(parsed.fragment).get("accessToken", [None])[0]
        if not token:
            try:
                token = page.evaluate(
                    "() => localStorage.getItem('accessToken') "
                    "|| sessionStorage.getItem('accessToken') || ''"
                )
            except Exception:
                pass
        if token:
            print("\n  Login successful! Token captured.")
            return token
        print(f"\r  Waiting for push approval... {int(deadline - time.time())}s left  ",
              end="", flush=True)
        page.wait_for_timeout(2000)

    raise TimeoutError("Push not approved in time.")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    print("""
╔══════════════════════════════════════════════════════════╗
║           WB CSC Calendar — API Endpoint Recorder        ║
╠══════════════════════════════════════════════════════════╣
║  WHAT THIS DOES:                                         ║
║  • Logs you in automatically via Okta                    ║
║  • Records every background API call (XHR/fetch)         ║
║  • You just browse normally for 5-10 minutes             ║
║  • Close the browser OR press Ctrl+C → saves registry    ║
╚══════════════════════════════════════════════════════════╝
""")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False, slow_mo=100)
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()

        # Attach listeners BEFORE login so auth API calls are also captured
        page.on("request", on_request)
        page.on("response", on_response)

        # Auto-save if user closes the browser window with X button
        page.on("close", lambda: save_registry())

        # Step 1: Login
        login_and_stay(page)

        # Step 2: Browse
        print(f"\n{'='*60}")
        print("  Step 2/3 — Browse the site now!")
        print(f"  Target: {TARGET_URL}")
        print("  Every XHR/fetch call will be printed here live.")
        print("  Click calendars, titles, projects, filters, search...")
        print("  Close the browser window OR press Ctrl+C when done.")
        print(f"{'='*60}\n")

        # Keep alive until Ctrl+C or browser window is closed
        try:
            while True:
                # wait_for_timeout raises if page is already closed
                try:
                    page.wait_for_timeout(1000)
                except Exception:
                    # Browser was closed by user — save and exit
                    break
        except KeyboardInterrupt:
            pass

        # Step 3: Save (no-op if already saved via page.on("close"))
        print("\n\n  Step 3/3 — Saving captured endpoints...")
        save_registry()

        try:
            browser.close()
        except Exception:
            pass  # Already closed — that's fine


if __name__ == "__main__":
    main()
