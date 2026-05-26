"""
Okta 2FA Authentication Automation for WB Applications.

Automates the Okta SAML SSO login flow using Playwright (headed browser),
waits for manual 2FA push approval, captures the JWT from the redirect URL,
and provides a requests.Session for subsequent authenticated API calls.

Supports multiple WB apps (CSC Calendar, Theatrical Portal, etc.) via
optional target_url / cache_file parameters on every public function.
Defaults fall back to the .env values for backward compatibility.

Usage:
    python okta_auth.py              # Full login flow (opens browser)
    python okta_auth.py --test       # Login + test an API call
    python okta_auth.py --cached     # Try cached token first, login if expired

Setup:
    1. pip install -r requirements.txt
    2. playwright install chromium
    3. cp .env.example .env   (fill in your credentials)
    4. python okta_auth.py
"""

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout

load_dotenv()

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
TARGET_URL = os.getenv("TARGET_URL", "https://cscalendar-stage.warnerbros.com")
OKTA_EMAIL = os.getenv("OKTA_EMAIL", "")
OKTA_PASSWORD = os.getenv("OKTA_PASSWORD", "")
MFA_TIMEOUT = int(os.getenv("MFA_TIMEOUT", "120"))
TOKEN_CACHE_FILE = Path(os.getenv("TOKEN_CACHE_FILE", ".token_cache.json"))


# ---------------------------------------------------------------------------
# Token cache — avoids 2FA on every run
# ---------------------------------------------------------------------------
def save_token(token: str, cache_file: Path | None = None) -> None:
    dest = cache_file or TOKEN_CACHE_FILE
    payload = {
        "access_token": token,
        "saved_at": datetime.now(timezone.utc).isoformat(),
    }
    dest.write_text(json.dumps(payload, indent=2))
    print(f"[+] Token saved to {dest}")


def load_cached_token(cache_file: Path | None = None) -> str | None:
    src = cache_file or TOKEN_CACHE_FILE
    if not src.exists():
        return None
    try:
        data = json.loads(src.read_text())
        return data.get("access_token")
    except (json.JSONDecodeError, KeyError):
        return None


def is_token_valid(
    token: str,
    target_url: str | None = None,
    health_path: str = "/csc/calendar/view",
) -> bool:
    """Hit a protected endpoint to check if the cached token still works."""
    base = target_url or TARGET_URL
    try:
        resp = requests.get(
            f"{base}{health_path}",
            headers={"Authorization": token},
            timeout=10,
        )
        return resp.status_code != 401
    except requests.RequestException:
        return False


# ---------------------------------------------------------------------------
# Browser automation — Playwright
# ---------------------------------------------------------------------------
_TOKEN_PARAM_NAMES = (
    "accessToken", "access_token", "token", "jwt", "id_token", "auth_token",
)


def extract_token_from_url(url: str) -> str | None:
    """
    After SAML validation the backend redirects to the frontend with a token
    in a query or fragment parameter. Try several common param names.
    """
    parsed = urlparse(url)
    params = parse_qs(parsed.query)

    for name in _TOKEN_PARAM_NAMES:
        val = params.get(name)
        if val:
            return val[0]

    if parsed.fragment:
        frag_params = parse_qs(parsed.fragment)
        for name in _TOKEN_PARAM_NAMES:
            val = frag_params.get(name)
            if val:
                return val[0]

    return None


def login_via_browser(
    target_url: str | None = None,
    pre_login_callback=None,
) -> str:
    """
    Open a headed Chromium browser, navigate to the target URL, fill Okta
    credentials, wait for the user to approve the 2FA push, and capture the
    JWT from the final redirect URL.

    Args:
        target_url:         Override the default TARGET_URL (for multi-app support).
        pre_login_callback: Optional callable(page, email) invoked after navigation
                            but before Okta form filling. Use this when the target
                            app has its own login page that must be completed before
                            Okta SSO kicks in (e.g. TDP's "Enter Email" page).

    Returns the JWT access token string.
    """
    url = target_url or TARGET_URL

    print(f"\n{'='*60}")
    print("  Okta 2FA Login — Browser Automation")
    print(f"{'='*60}")
    print(f"  Target : {url}")
    print(f"  Email  : {OKTA_EMAIL}")
    print(f"  Timeout: {MFA_TIMEOUT}s for push approval")
    print(f"{'='*60}\n")

    if not OKTA_EMAIL or not OKTA_PASSWORD:
        print("[!] OKTA_EMAIL and OKTA_PASSWORD must be set in .env")
        sys.exit(1)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=False,
            slow_mo=300,
        )
        context = browser.new_context(
            viewport={"width": 1280, "height": 800},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        )
        page = context.new_page()

        # ── Step 1: Navigate to target URL → redirects to Okta ──
        print("[1/5] Navigating to target URL...")
        page.goto(url, wait_until="networkidle", timeout=30_000)
        print(f"      Landed on: {page.url}")

        # ── Step 1.5: App-specific pre-login (e.g. TDP's own email form) ──
        if pre_login_callback:
            print("[1.5/5] Handling app-specific login page...")
            pre_login_callback(page, OKTA_EMAIL)
            page.wait_for_load_state("networkidle", timeout=30_000)
            print(f"      Now on: {page.url}")

        # ── Step 2: Fill email/username ──
        print("[2/5] Filling email...")
        _fill_okta_email(page)

        # ── Step 3: Fill password ──
        print("[3/5] Filling password...")
        _fill_okta_password(page)
        page.wait_for_timeout(2000)

        # ── Step 3.5: Select Push Notification if method selection screen appears ──
        _select_push_notification(page)

        # ── Step 4: Wait for 2FA push approval ──
        print(f"[4/5] Waiting for 2FA push approval (up to {MFA_TIMEOUT}s)...")
        print("      >>> Check your Okta Verify app on your phone! <<<")
        token = _wait_for_redirect_token(page, target_url=url)

        # ── Step 5: Done ──
        print(f"\n[5/5] Authentication successful!")
        print(f"      Token (first 50 chars): {token[:50]}...")

        browser.close()

    return token


def _fill_okta_email(page) -> None:
    """Detect and fill the Okta email/username field."""
    # Okta uses various selectors across versions; try common ones
    email_selectors = [
        'input[name="identifier"]',       # Okta Identity Engine
        'input[name="username"]',          # Classic Okta
        'input[id="okta-signin-username"]',
        'input[type="email"]',
        'input[id="idp-discovery-username"]',
    ]
    email_input = _wait_for_any_selector(page, email_selectors, timeout=15_000)
    email_input.fill(OKTA_EMAIL)

    # Click "Next" if the form separates email and password
    next_selectors = [
        'input[type="submit"][value="Next"]',
        'input[type="submit"]',
        'button:has-text("Next")',
        'button:has-text("Sign In")',
        '#okta-signin-submit',
    ]
    next_btn = _wait_for_any_selector(page, next_selectors, timeout=5_000)
    if next_btn:
        next_btn.click()
        page.wait_for_timeout(2000)


def _fill_okta_password(page) -> None:
    """Detect and fill the Okta password field, then submit."""
    password_selectors = [
        'input[name="credentials.passcode"]',  # Okta Identity Engine
        'input[name="password"]',               # Classic Okta
        'input[id="okta-signin-password"]',
        'input[type="password"]',
    ]
    password_input = _wait_for_any_selector(page, password_selectors, timeout=10_000)
    if password_input:
        password_input.fill(OKTA_PASSWORD)

    # Submit / Verify
    submit_selectors = [
        'input[type="submit"][value="Verify"]',
        'input[type="submit"][value="Sign in"]',
        'input[type="submit"]',
        'button:has-text("Verify")',
        'button:has-text("Sign in")',
        'button:has-text("Sign In")',
        '#okta-signin-submit',
    ]
    submit_btn = _wait_for_any_selector(page, submit_selectors, timeout=5_000)
    if submit_btn:
        submit_btn.click()


def _select_push_notification(page) -> bool:
    """
    Detect the MFA method selection screen and click the Push Notification option.

    This screen appears after password submission when Okta requires the user to
    choose a verification method. It may or may not appear depending on Okta policy.

    Returns True if the push option was selected, False if screen was not found.
    """
    print("[3.5/5] Checking for MFA method selection screen...")

    # Selectors that identify the Push Notification / Okta Verify option
    push_selectors = [
        # Exact selector from inspecting the WB CSC Calendar Okta screen
        'a[aria-label*="push notification"]',
        'a[aria-label*="Push notification"]',
        'a.select-factor[aria-label*="push"]',
        # Okta Identity Engine — factor list items
        'div[data-se="okta_verify-push"] button',
        'div[data-se="push"] button',
        # Text-based selectors for the Select button next to Push
        'li:has-text("Push notification") button',
        'li:has-text("Okta Verify") button',
        'div:has-text("Push notification") button[data-se="select-factor"]',
        # Classic Okta
        'a:has-text("Send Push")',
        'input[value="Send Push"]',
        # Generic — any button/link with push-related text
        'button:has-text("Push")',
        'a:has-text("Push")',
        '[data-testid*="push"]',
    ]

    push_btn = _wait_for_any_selector(page, push_selectors, timeout=10_000)
    if push_btn:
        print("      Found Push Notification option — clicking Select...")
        push_btn.click()
        page.wait_for_timeout(1500)
        print("      Push selected successfully.")
        return True

    print("      MFA selection screen not found — assuming push was auto-triggered.")
    return False


_STORAGE_JS = """() => {
    // Helper: recursively dig for a JWT string inside an object
    function findJwt(obj, depth) {
        if (!obj || depth > 3) return '';
        if (typeof obj === 'string' && obj.startsWith('eyJ') && obj.length > 100) return obj;
        if (typeof obj === 'object') {
            // Prioritised key names
            for (const k of ['accessToken', 'access_token', 'token', 'idToken', 'id_token', 'jwt']) {
                const v = obj[k];
                if (typeof v === 'string' && v.startsWith('eyJ') && v.length > 100) return v;
                if (typeof v === 'object' && v) {
                    const inner = findJwt(v, depth + 1);
                    if (inner) return inner;
                }
            }
        }
        return '';
    }

    for (const store of [localStorage, sessionStorage]) {
        // 1. Check okta-token-storage first (Okta SDK standard key)
        const oktaVal = store.getItem('okta-token-storage');
        if (oktaVal) {
            try {
                const parsed = JSON.parse(oktaVal);
                const t = findJwt(parsed, 0);
                if (t) return t;
            } catch(e) {}
        }
        // 2. Check common simple keys for a raw JWT
        for (const key of ['accessToken', 'access_token', 'token', 'jwt', 'id_token', 'auth_token', 'authToken']) {
            const val = store.getItem(key);
            if (val && val.startsWith('eyJ') && val.length > 100) return val;
        }
        // 3. Scan ALL keys
        for (let i = 0; i < store.length; i++) {
            const key = store.key(i);
            const val = store.getItem(key);
            if (val && val.startsWith('eyJ') && val.length > 100) return val;
            if (val && val.length > 50 && val.includes('"accessToken"')) {
                try {
                    const t = findJwt(JSON.parse(val), 0);
                    if (t) return t;
                } catch(e) {}
            }
        }
    }
    // 4. Check cookies
    for (const c of document.cookie.split(';')) {
        const val = c.split('=').slice(1).join('=').trim();
        if (val.startsWith('eyJ') && val.length > 100) return val;
    }
    return '';
}"""


def _wait_for_redirect_token(
    page,
    poll_interval: float = 2.0,
    target_url: str | None = None,
) -> str:
    """
    After password submission, Okta sends a push notification.
    Poll the browser URL and page storage until we find a JWT token.
    Checks: URL query/fragment params, localStorage, sessionStorage, cookies.
    """
    url = target_url or TARGET_URL
    target_domain = url.split("//")[1].split("/")[0]
    deadline = time.time() + MFA_TIMEOUT
    dots = 0
    prev_url = page.url

    while time.time() < deadline:
        current_url = page.url

        # 1. Check URL params (accessToken, access_token, token, jwt, ...)
        token = extract_token_from_url(current_url)
        if token:
            return token

        # 2. If we've navigated away from Okta back to the target domain,
        #    search browser storage and cookies for a JWT
        on_target = target_domain in current_url
        url_changed = current_url != prev_url
        prev_url = current_url

        if on_target or url_changed:
            try:
                token_from_storage = page.evaluate(_STORAGE_JS)
                if token_from_storage:
                    print(f"\r      Token captured from browser storage.     ")
                    return token_from_storage
            except Exception:
                pass

        dots += 1
        status = "." * (dots % 4)
        print(f"\r      Waiting for push approval{status}    ", end="", flush=True)
        page.wait_for_timeout(int(poll_interval * 1000))

    print()
    raise TimeoutError(
        f"2FA push was not approved within {MFA_TIMEOUT} seconds. "
        "Make sure you have Okta Verify on your phone and approve the push."
    )


def _wait_for_any_selector(page, selectors: list[str], timeout: int = 10_000):
    """Try multiple CSS selectors and return the first one that appears."""
    for selector in selectors:
        try:
            element = page.wait_for_selector(selector, timeout=timeout // len(selectors))
            if element and element.is_visible():
                return element
        except PlaywrightTimeout:
            continue
    return None


# ---------------------------------------------------------------------------
# Authenticated session builder
# ---------------------------------------------------------------------------
def build_session(token: str) -> requests.Session:
    """Build a requests.Session with the JWT token pre-loaded."""
    session = requests.Session()
    session.headers.update({
        "Authorization": token,
        "Content-Type": "application/json",
        "Accept": "application/json",
    })
    return session


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------
def get_authenticated_session(
    use_cache: bool = True,
    target_url: str | None = None,
    cache_file: Path | None = None,
    health_path: str = "/csc/calendar/view",
) -> tuple[str, requests.Session]:
    """
    High-level function: returns (token, session).

    Args:
        use_cache:   Try the cached token before opening the browser.
        target_url:  Override TARGET_URL (e.g. for TDP portal).
        cache_file:  Override TOKEN_CACHE_FILE (separate cache per app).
        health_path: Endpoint used to validate cached tokens.
    """
    if use_cache:
        cached = load_cached_token(cache_file=cache_file)
        if cached:
            print("[*] Found cached token, validating...")
            if is_token_valid(cached, target_url=target_url, health_path=health_path):
                print("[+] Cached token is valid! Skipping browser login.")
                return cached, build_session(cached)
            else:
                print("[-] Cached token expired or invalid. Proceeding to browser login.")

    token = login_via_browser(target_url=target_url)
    save_token(token, cache_file=cache_file)
    return token, build_session(token)


def main():
    use_cache = "--cached" in sys.argv
    run_test = "--test" in sys.argv

    token, session = get_authenticated_session(use_cache=use_cache)

    print(f"\n{'='*60}")
    print("  Authentication Complete")
    print(f"{'='*60}")
    print(f"  Token : {token[:80]}...")
    print(f"  Cached: {TOKEN_CACHE_FILE}")
    print(f"{'='*60}")

    if run_test:
        print("\n[*] Running test API call...")
        try:
            resp = session.get(f"{TARGET_URL}/csc/calendar/view", timeout=15)
            print(f"    Status: {resp.status_code}")
            print(f"    Body  : {resp.text[:500]}")
        except requests.RequestException as e:
            print(f"    Error: {e}")

    print("\n[*] You can now use the session object for API calls:")
    print('    session.get(f"{TARGET_URL}/csc/calendar/view")')
    print('    session.post(f"{TARGET_URL}/csc/some-endpoint", json={...})')

    return token, session


if __name__ == "__main__":
    main()
