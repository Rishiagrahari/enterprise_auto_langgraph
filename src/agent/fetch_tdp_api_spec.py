"""
Fetch the API spec for the WB Theatrical Distribution Portal (TDP).

HOW IT WORKS:
    1. Authenticates to https://tdp-dev.warnerbros.com via Okta SSO
       (reuses okta_auth.py with TDP-specific target URL and token cache)
    2. Discovers the backend API gateway URL by:
       a. Intercepting XHR/fetch network requests made by the frontend
       b. Scanning loaded JS bundles for environment/apiUrl config
    3. Tries common OpenAPI spec paths on the discovered gateway
    4. Parses the OpenAPI JSON → extracts every endpoint
    5. Saves the result as tdp_api_registry.json

Run:
    uv run src/agent/fetch_tdp_api_spec.py
"""

import base64
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout

load_dotenv()

_here = Path(__file__).resolve().parent
sys.path.insert(0, str(_here))

# Reuse OpenAPI parsing logic from the CSC fetcher
from fetch_api_spec import parse_openapi_to_registry, _schema_type  # noqa: E402

# ── Config ────────────────────────────────────────────────────────────────────

TDP_TARGET_URL      = os.getenv("TDP_TARGET_URL", "https://tdp-dev.warnerbros.com")
TDP_API_GATEWAY_URL = os.getenv("TDP_API_GATEWAY_URL", "")
TDP_TOKEN_CACHE     = Path(os.getenv("TDP_TOKEN_CACHE_FILE", ".tdp_token_cache.json"))
TDP_BASE_PATH       = os.getenv("TDP_BASE_PATH", "")
REGISTRY_FILE       = Path("tdp_api_registry.json")

OKTA_EMAIL    = os.getenv("OKTA_EMAIL", "")
OKTA_PASSWORD = os.getenv("OKTA_PASSWORD", "")
MFA_TIMEOUT   = int(os.getenv("MFA_TIMEOUT", "120"))

API_DOCS_CANDIDATES = [
    "/v3/api-docs",
    "/v2/api-docs",
    "/swagger/v1/swagger.json",
    "/api-docs",
    "/openapi.json",
]


# ── Token helpers ─────────────────────────────────────────────────────────────

def _decode_jwt_payload(token: str) -> dict:
    try:
        payload_b64 = token.split(".")[1]
        padding = 4 - len(payload_b64) % 4
        payload_b64 += "=" * (padding % 4)
        return json.loads(base64.urlsafe_b64decode(payload_b64))
    except Exception:
        return {}


def load_cached_token() -> str | None:
    if not TDP_TOKEN_CACHE.exists():
        return None
    try:
        data = json.loads(TDP_TOKEN_CACHE.read_text())
        token = data.get("access_token", "")
    except Exception:
        return None

    if not token:
        return None

    claims = _decode_jwt_payload(token)
    exp = claims.get("exp", 0)
    now = int(time.time())

    if exp and now >= exp:
        saved_at = data.get("saved_at", "unknown")
        exp_dt = datetime.fromtimestamp(exp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        print(f"  [!] Cached TDP token expired at {exp_dt}")
        print(f"      (was saved at {saved_at})")
        return None

    remaining = exp - now
    exp_dt = datetime.fromtimestamp(exp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    print(f"  [+] TDP token valid — expires at {exp_dt} ({remaining // 60}m {remaining % 60}s remaining)")
    return token


def _tdp_pre_login(page, email: str) -> None:
    """
    Handle TDP's own login page that appears before Okta SSO.
    TDP shows an "Enter Email" field and a submit button; fill and click
    to trigger the Okta redirect.
    """
    from playwright.sync_api import TimeoutError as PwTimeout  # noqa: PLC0415

    email_selectors = [
        'input[placeholder*="Enter Email"]',
        'input[placeholder*="enter email"]',
        'input[placeholder*="Email"]',
        'input[type="email"]',
        'input[name="email"]',
        'input[id*="email"]',
    ]
    email_input = None
    for sel in email_selectors:
        try:
            el = page.wait_for_selector(sel, timeout=3_000)
            if el and el.is_visible():
                email_input = el
                break
        except PwTimeout:
            continue

    if not email_input:
        print("      No TDP email field found — may already be on Okta.")
        return

    print(f"      Found TDP email field — entering {email}")
    email_input.fill(email)
    page.wait_for_timeout(500)

    # Click the submit button next to the email field
    submit_selectors = [
        '.input-group button',
        '.input-group input[type="submit"]',
        '.input-group .btn',
        'button[type="submit"]',
        'button:has-text("Submit")',
        'button:has-text("Login")',
        'button:has-text("Sign In")',
        'button:has-text("Go")',
        'input[type="submit"]',
    ]
    for sel in submit_selectors:
        try:
            btn = page.wait_for_selector(sel, timeout=2_000)
            if btn and btn.is_visible():
                print("      Clicking submit button...")
                btn.click()
                return
        except PwTimeout:
            continue

    # Fallback: press Enter on the email field
    print("      No submit button found — pressing Enter...")
    email_input.press("Enter")


def reauthenticate() -> str:
    print("\n  TDP token expired — launching Okta login...")
    print("  (A browser window will open)\n")
    import okta_auth  # noqa: PLC0415
    token = okta_auth.login_via_browser(
        target_url=TDP_TARGET_URL,
        pre_login_callback=_tdp_pre_login,
    )
    okta_auth.save_token(token, cache_file=TDP_TOKEN_CACHE)
    return token


# ── JS bundle endpoint extraction ─────────────────────────────────────────────

# Path segments that are clearly not API endpoints
_SKIP_SEGMENTS = {
    "assets", "static", "node_modules", "favicon", "chunk", "vendor",
    "polyfills", "runtime", "styles", "scripts", "fonts", "images",
    "index.html", "manifest", "service-worker", "workbox", "webpack",
    "environment", "src", "app", "core", "shared", "common", "utils",
    "components", "modules", "services", "guards", "interceptors",
    "pipes", "directives", "models", "interfaces", "enums", "constants",
}


_AUTH_PREFIXES = (
    "/api/v1/", "/auth/", "/idp/", "/login/", "/oauth2",
    "/v1/", "/xl/", "/.well-known/",
)


def _is_api_path(path: str) -> bool:
    """Heuristic: does this string look like a backend API path?"""
    if not path or not path.startswith("/"):
        return False
    if len(path) < 3 or len(path) > 120:
        return False
    if any(path.startswith(p) for p in _AUTH_PREFIXES):
        return False
    if re.search(r'\.\w{1,5}$', path):
        return False
    parts = [p for p in path.split("/") if p]
    if not parts:
        return False
    if parts[0].lower() in _SKIP_SEGMENTS:
        return False
    if not any(re.match(r'^[a-zA-Z]', p) for p in parts):
        return False
    return True


def _infer_method(context: str) -> str:
    """Try to infer HTTP method from the surrounding JS code context."""
    ctx = context.lower()
    if ".post(" in ctx or "post(" in ctx or "method:'post'" in ctx or 'method:"post"' in ctx:
        return "POST"
    if ".put(" in ctx or "put(" in ctx or "method:'put'" in ctx or 'method:"put"' in ctx:
        return "PUT"
    if ".delete(" in ctx or "delete(" in ctx:
        return "DELETE"
    if ".patch(" in ctx or "patch(" in ctx:
        return "PATCH"
    return "GET"


def extract_endpoints_from_js(token: str, api_gateway: str) -> list[dict]:
    """
    Load the TDP frontend, fetch all JS bundles, and extract API endpoint
    paths from the compiled source code.

    This mimics what the CSC fetcher did with KNOWN_API_PATHS from apiPath.ts,
    but does it automatically by scanning the compiled JS.
    """
    print("\n  Scanning JS bundles for API endpoints...")

    all_endpoints: dict[str, str] = {}  # path -> method
    network_endpoints: list[dict] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": 1280, "height": 800},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/145.0.0.0 Safari/537.36"
            ),
        )
        page = context.new_page()

        # Also capture live API calls from page load
        def on_response(response):
            url = response.url
            parsed = urlparse(url)
            if api_gateway and urlparse(api_gateway).netloc == parsed.netloc:
                ct = response.headers.get("content-type", "")
                if "json" in ct:
                    network_endpoints.append({
                        "method": response.request.method,
                        "path": parsed.path,
                    })

        page.on("response", on_response)

        # Navigate to TDP (with auth token injected via okta-token-storage)
        print("  Loading TDP frontend (headless)...")
        page.goto(TDP_TARGET_URL, wait_until="domcontentloaded", timeout=30_000)

        # Inject the token the way TDP's Okta SDK expects it
        okta_storage = json.dumps({"accessToken": {"accessToken": token, "tokenType": "Bearer"}})
        page.evaluate(f"() => localStorage.setItem('okta-token-storage', '{okta_storage}')")
        page.reload(wait_until="networkidle", timeout=30_000)
        page.wait_for_timeout(3000)

        # Get ALL script URLs (not just main — Angular lazy-loads chunks too)
        js_urls = page.evaluate("""
            () => {
                const scripts = Array.from(document.querySelectorAll('script[src]')).map(s => s.src);
                return scripts.filter(s => s.endsWith('.js'));
            }
        """)

        print(f"  Found {len(js_urls)} JS bundles to scan...")

        for js_url in js_urls:
            try:
                resp = page.request.get(js_url)
                body = resp.text()
            except Exception:
                continue

            if len(body) < 100:
                continue

            # Pattern 1: Quoted strings that look like API paths
            # Matches "/word/word", "/word/word-word", "/word"
            path_matches = re.findall(
                r'''["'](/[a-zA-Z][a-zA-Z0-9_-]*/[a-zA-Z0-9_/-]*)["']''',
                body,
            )

            # Pattern 2: Angular/Axios HTTP calls — .get("/path"), .post("/path")
            http_call_matches = re.findall(
                r'''\.(?:get|post|put|delete|patch)\s*\(\s*["'`]([^"'`]+)["'`]''',
                body,
                re.IGNORECASE,
            )

            # Pattern 3: String concatenation with apiUrl/baseUrl
            # e.g. environment.apiUrl + "/user/profile"
            concat_matches = re.findall(
                r'''(?:apiUrl|baseUrl|api_url|API_URL|apiBase)\s*\+\s*["'`](/[^"'`]+)["'`]''',
                body,
            )

            # Pattern 4: Template literals like `${apiUrl}/user/profile`
            template_matches = re.findall(
                r'''\$\{[^}]*(?:apiUrl|baseUrl|api)\}(/[a-zA-Z0-9_/-]+)''',
                body,
            )

            all_paths = set(path_matches + http_call_matches + concat_matches + template_matches)

            for raw_path in all_paths:
                # Clean up: remove trailing template/interpolation artifacts
                path = re.sub(r'\$\{.*?\}', '', raw_path).rstrip("/")
                if not _is_api_path(path):
                    continue

                # Try to infer the HTTP method from the surrounding context
                idx = body.find(raw_path)
                context_start = max(0, idx - 80)
                context = body[context_start:idx + len(raw_path) + 20]
                method = _infer_method(context)

                if path not in all_endpoints:
                    all_endpoints[path] = method

        browser.close()

    # Merge network-recorded endpoints (higher confidence)
    for ep in network_endpoints:
        all_endpoints[ep["path"]] = ep["method"]

    print(f"  Extracted {len(all_endpoints)} API endpoints from JS bundles + network.")

    # Build registry entries
    endpoints = []
    for path, method in sorted(all_endpoints.items()):
        tag = path.split("/")[1] if "/" in path[1:] else "api"
        endpoints.append({
            "method": method,
            "path": path,
            "full_url": f"{api_gateway}{path}",
            "summary": "",
            "description": "Extracted from frontend JS bundle",
            "tags": [tag],
            "parameters": [],
            "request_body_schema": None,
            "response_schema": None,
            "operation_id": "",
            "source": "js_bundle",
        })

    return endpoints


# ── Fetch the spec ────────────────────────────────────────────────────────────

def make_auth_headers(token: str) -> dict:
    return {
        "authorization": token,
        "accept": "application/json, text/plain, */*",
        "referer": TDP_TARGET_URL + "/",
        "origin": TDP_TARGET_URL,
        "user-agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/145.0.0.0 Safari/537.36"
        ),
    }


def fetch_openapi_spec(token: str, api_gateway: str, base_path: str) -> dict | None:
    headers = make_auth_headers(token)

    # Build candidate paths: try with and without base_path
    paths_to_try = list(API_DOCS_CANDIDATES)
    if base_path:
        paths_to_try = [f"{base_path}{p}" for p in API_DOCS_CANDIDATES] + paths_to_try

    for path in paths_to_try:
        url = f"{api_gateway}{path}"
        print(f"\n  Trying: GET {url}")
        try:
            resp = requests.get(url, headers=headers, timeout=15)
            ct = resp.headers.get("content-type", "")
            print(f"  -> HTTP {resp.status_code}  content-type: {ct}  ({len(resp.content)} bytes)")

            if resp.status_code in (401, 403):
                print(f"  {resp.status_code} body: {resp.text[:200]}")
                continue

            if resp.status_code == 200 and "json" in ct:
                data = resp.json()
                if "paths" in data or "openapi" in data or "swagger" in data:
                    print(f"  Found OpenAPI spec at {url}")
                    return data
                else:
                    print(f"  JSON but not an OpenAPI spec: {str(data)[:200]}")

        except Exception as e:
            print(f"  Error: {e}")

    return None


# ── Build registry from recorded requests (fallback) ─────────────────────────

def build_registry_from_network(recorded: list[dict], api_gateway: str) -> list[dict]:
    """Build an endpoint registry from intercepted network requests."""
    seen = set()
    endpoints = []
    for req in recorded:
        path = req["path"]
        method = req["method"]
        key = f"{method}:{path}"
        if key in seen:
            continue
        seen.add(key)
        endpoints.append({
            "method": method,
            "path": path,
            "full_url": f"{api_gateway}{path}",
            "summary": "",
            "description": f"Discovered from network recording (HTTP {req.get('status', '?')})",
            "tags": [path.split("/")[1] if "/" in path[1:] else "api"],
            "parameters": [],
            "request_body_schema": None,
            "response_schema": None,
            "operation_id": "",
            "source": "network_recording",
        })
    return endpoints


# ── Save ──────────────────────────────────────────────────────────────────────

def save_registry(
    spec: dict | None,
    endpoints: list[dict],
    api_gateway: str,
    base_path: str,
) -> None:
    info = spec.get("info", {}) if spec else {}
    registry = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "target_url": TDP_TARGET_URL,
        "api_gateway_url": api_gateway,
        "base_path": base_path,
        "api_title": info.get("title", "WB Theatrical Distribution Portal API"),
        "api_version": info.get("version", "dev"),
        "source": "openapi_spec" if spec else "network_recording",
        "total_endpoints": len(endpoints),
        "endpoints": endpoints,
    }
    REGISTRY_FILE.write_text(json.dumps(registry, indent=2))

    print(f"\n{'='*60}")
    print(f"  Saved {len(endpoints)} endpoints -> {REGISTRY_FILE}")
    print(f"{'='*60}")

    by_tag: dict[str, list] = {}
    for ep in endpoints:
        tag = ep["tags"][0] if ep["tags"] else "untagged"
        by_tag.setdefault(tag, []).append(ep)

    for tag, eps in sorted(by_tag.items()):
        print(f"\n  [{tag}]")
        for ep in eps:
            print(f"    {ep['method']:<6} {ep['path']}")
            if ep.get("summary"):
                print(f"           -> {ep['summary']}")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    print("""
+----------------------------------------------------------+
|     WB Theatrical Portal (TDP) -- API Spec Fetcher        |
+----------------------------------------------------------+
|  Authenticates via Okta, discovers API endpoints from     |
|  OpenAPI spec or JS bundles, saves tdp_api_registry.json  |
+----------------------------------------------------------+
""")

    # Step 1: Get token
    print("  Step 1/3 -- Loading TDP auth token...")
    token = load_cached_token()
    if not token:
        token = reauthenticate()

    api_gateway = TDP_API_GATEWAY_URL
    base_path = TDP_BASE_PATH

    if not api_gateway:
        print("\n  [!] TDP_API_GATEWAY_URL not set in .env.")
        print("      Set it to the discovered gateway and re-run.")
        return

    # Step 2: Try OpenAPI spec first
    print(f"\n  Step 2/3 -- Trying OpenAPI spec from {api_gateway}...")
    spec = fetch_openapi_spec(token, api_gateway, base_path)

    if spec:
        info = spec.get("info", {})
        print(f"\n  API Title  : {info.get('title', 'N/A')}")
        print(f"  API Version: {info.get('version', 'N/A')}")
        print(f"  Paths found: {len(spec.get('paths', {}))}")
        endpoints = parse_openapi_to_registry(spec)
    else:
        # Step 2b: Scan JS bundles for API paths (same approach as CSC's apiPath.ts)
        print("\n  OpenAPI spec not available — extracting endpoints from JS bundles...")
        endpoints = extract_endpoints_from_js(token, api_gateway)

    # Step 3: Save
    if endpoints:
        print(f"\n  Step 3/3 -- Saving registry...")
        save_registry(spec, endpoints, api_gateway, base_path)
        print(f"\n  Done! Run the agent next:")
        print(f"  uv run src/agent/wb_tdp_agent.py\n")
    else:
        print("\n  No endpoints discovered. The JS bundles may be obfuscated.")
        print("  You can manually add known paths to tdp_api_registry.json.\n")


if __name__ == "__main__":
    main()
