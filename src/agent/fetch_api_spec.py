"""
Fetch the full OpenAPI spec from the WB CSC Calendar backend.

HOW IT WORKS:
    1. Reads the saved JWT from .token_cache.json
    2. Checks if the token is still valid (not expired)
    3. If expired → re-authenticates via Okta (opens browser, MFA push)
    4. Makes ONE authenticated GET request to:
           /calendar/csc/v3/api-docs
    5. Parses the OpenAPI JSON → extracts every endpoint, its parameters,
       request body schema, and response shape
    6. Saves the result as api_registry.json (used by the LLM agent)

WHY THIS IS BETTER THAN BROWSER RECORDING:
    The OpenAPI spec is a machine-readable contract that lists every
    endpoint the backend exposes.  One HTTP call gives us more information
    than hours of manual browsing.

Run:
    uv run src/agent/fetch_api_spec.py
"""

import base64
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv()

# ── Config ────────────────────────────────────────────────────────────────────

TARGET_URL       = os.getenv("TARGET_URL", "https://cscalendar-stage.warnerbros.com")
# The actual backend API server (discovered from Angular environment config in JS bundle)
API_GATEWAY_URL  = os.getenv("API_GATEWAY_URL", "https://cscalendar-api-stage.warnerbros.com")
TOKEN_CACHE_FILE = Path(os.getenv("TOKEN_CACHE_FILE", ".token_cache.json"))
REGISTRY_FILE    = Path("api_registry.json")

# Candidate OpenAPI spec paths to try on the API gateway
API_DOCS_CANDIDATES = [
    "/v3/api-docs",
    "/calendar/csc/v3/api-docs",
    "/csc/v3/api-docs",
    "/v2/api-docs",
]

# Known API paths extracted from the Angular JS bundle (src/assets/constants/apiPath.ts)
# Full URL = API_GATEWAY_URL + "/" + path
KNOWN_API_PATHS = {
    "CALENDAR_VIEW":            ("GET",    "csc/calendar-view"),
    "SEARCH":                   ("POST",   "csc/search"),
    "CALENDAR_VIEW_BY_FILTER":  ("POST",   "csc/calendar-filter"),
    "FILTER_LIST":              ("GET",    "csc/filter"),
    "ASSUMPTIONS_GET":          ("GET",    "csc/assumptions"),
    "ASSUMPTIONS_UPDATE":       ("PUT",    "csc/assumptions/edit"),
    "CREATE_TITLE_POST":        ("POST",   "csc/title"),
    "PAGE_DATA_ENDPOINT":       ("GET",    "csc/page/data"),
    "CREATE_TITLE_DAYS":        ("GET",    "csc/formats/details"),
    "CHANGE_LOG_DETAILS":       ("GET",    "csc/audit"),
    "TITLE_MANAGEMENT_VIEW":    ("GET",    "csc/title-view"),
    "TITLE_LIST_BY_FILTER":     ("POST",   "csc/calendar/title-filter"),
    "USER_PROFILE":             ("GET",    "csc/user/profile"),
    "ADD_EVENT":                ("POST",   "csc/event"),
    "GET_ALL_EVENTS":           ("GET",    "csc/event-data"),
    "TITLE_UPDATE":             ("PUT",    "csc/title/update"),
    "TITLE_MANUAL_UPDATE":      ("PUT",    "csc/title/manual/update"),
    "TITLE_DETAILS":            ("GET",    "csc/title/details"),
}


# ── Token helpers ─────────────────────────────────────────────────────────────

def _decode_jwt_payload(token: str) -> dict:
    """
    Decode the JWT payload WITHOUT verifying the signature.
    We only need the exp/iat claims to check expiry.

    JWT format: header.payload.signature  (all base64url encoded)
    """
    try:
        payload_b64 = token.split(".")[1]
        # base64url uses - and _ instead of + and /; pad to multiple of 4
        padding = 4 - len(payload_b64) % 4
        payload_b64 += "=" * (padding % 4)
        return json.loads(base64.urlsafe_b64decode(payload_b64))
    except Exception:
        return {}


def load_cached_token() -> str | None:
    """Load the token from cache file. Return None if missing or expired."""
    if not TOKEN_CACHE_FILE.exists():
        return None

    try:
        data = json.loads(TOKEN_CACHE_FILE.read_text())
        token = data.get("access_token", "")
    except Exception:
        return None

    if not token:
        return None

    # Check JWT expiry
    claims = _decode_jwt_payload(token)
    exp = claims.get("exp", 0)
    now = int(time.time())

    if exp and now >= exp:
        saved_at = data.get("saved_at", "unknown")
        exp_dt = datetime.fromtimestamp(exp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        print(f"  [!] Cached token expired at {exp_dt}")
        print(f"      (was saved at {saved_at})")
        return None

    remaining = exp - now
    exp_dt = datetime.fromtimestamp(exp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    print(f"  [✓] Token valid — expires at {exp_dt} ({remaining // 60}m {remaining % 60}s remaining)")
    return token


def reauthenticate() -> str:
    """Run okta_auth.py to get a fresh token. Returns the new token."""
    print("\n  Token expired — launching Okta login to get a fresh one...")
    print("  (A browser window will open)\n")

    _here = Path(__file__).resolve().parent
    sys.path.insert(0, str(_here))
    import okta_auth  # noqa: PLC0415

    token = okta_auth.login_via_browser()
    return token


# ── Fetch the spec ─────────────────────────────────────────────────────────────

def make_auth_headers(token: str) -> dict:
    """
    Build the exact headers the Angular app sends to the API gateway.
    Discovered by intercepting live browser requests:
      - Header name: 'authorization' (lowercase, no 'Bearer' prefix)
      - Referer must be set to the frontend URL
    """
    return {
        "authorization": token,           # raw JWT, no "Bearer" prefix
        "accept": "application/json, text/plain, */*",
        "referer": TARGET_URL + "/",
        "origin": TARGET_URL,
        "user-agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/145.0.0.0 Safari/537.36"
        ),
    }


def fetch_openapi_spec(token: str) -> dict | None:
    """
    Try each candidate OpenAPI spec path on the API gateway.
    Returns the parsed OpenAPI JSON dict, or None if none work.
    """
    headers = make_auth_headers(token)

    for path in API_DOCS_CANDIDATES:
        url = f"{API_GATEWAY_URL}{path}"
        print(f"\n  Trying: GET {url}")
        try:
            resp = requests.get(url, headers=headers, timeout=15)
            ct = resp.headers.get("content-type", "")
            print(f"  → HTTP {resp.status_code}  content-type: {ct}  ({len(resp.content)} bytes)")

            if resp.status_code == 401:
                print(f"  401 body: {resp.text[:200]}")
                # Don't raise immediately — try other paths first
                continue
            if resp.status_code == 403:
                print(f"  403 body: {resp.text[:200]}")
                continue

            if resp.status_code == 200 and "json" in ct:
                data = resp.json()
                if "paths" in data or "openapi" in data or "swagger" in data:
                    print(f"  ✓ Found OpenAPI spec at {url}")
                    return data
                else:
                    print(f"  JSON but not an OpenAPI spec: {str(data)[:200]}")

        except Exception as e:
            print(f"  Error: {e}")

    return None


# ── Parse OpenAPI → registry ──────────────────────────────────────────────────

def parse_openapi_to_registry(spec: dict) -> list[dict]:
    """
    Convert an OpenAPI 3.x spec dict into a flat list of endpoint records
    that the LLM agent can read.

    Each record has:
      method, path, summary, description, parameters, request_body_schema,
      response_schema, tags
    """
    endpoints = []
    paths = spec.get("paths", {})

    for path, path_item in paths.items():
        for method in ("get", "post", "put", "patch", "delete", "head", "options"):
            op = path_item.get(method)
            if not op:
                continue

            # Parameters (path, query, header)
            params = []
            for p in op.get("parameters", []):
                params.append({
                    "name": p.get("name"),
                    "in": p.get("in"),       # "path", "query", "header"
                    "required": p.get("required", False),
                    "type": _schema_type(p.get("schema", {})),
                    "description": p.get("description", ""),
                })

            # Request body schema (for POST/PUT/PATCH)
            req_body = op.get("requestBody", {})
            req_schema = None
            if req_body:
                content = req_body.get("content", {})
                json_content = content.get("application/json", {})
                req_schema = json_content.get("schema")

            # Response schema (200 or first 2xx)
            resp_schema = None
            for code, resp_obj in op.get("responses", {}).items():
                if str(code).startswith("2"):
                    content = resp_obj.get("content", {})
                    json_content = content.get("application/json", {})
                    resp_schema = json_content.get("schema")
                    break

            endpoints.append({
                "method": method.upper(),
                "path": path,
                "summary": op.get("summary", ""),
                "description": op.get("description", ""),
                "tags": op.get("tags", []),
                "parameters": params,
                "request_body_schema": req_schema,
                "response_schema": resp_schema,
                "operation_id": op.get("operationId", ""),
            })

    return endpoints


def _schema_type(schema: dict) -> str:
    """Return a human-readable type string from an OpenAPI schema object."""
    if not schema:
        return "any"
    t = schema.get("type", "")
    fmt = schema.get("format", "")
    ref = schema.get("$ref", "")
    if ref:
        return ref.split("/")[-1]  # e.g. "#/components/schemas/TitleDTO" → "TitleDTO"
    if t == "array":
        items = schema.get("items", {})
        return f"array[{_schema_type(items)}]"
    return f"{t}({fmt})" if fmt else t or "any"


# ── Save ──────────────────────────────────────────────────────────────────────

def build_registry_from_known_paths() -> list[dict]:
    """
    Fallback: build a registry from the hardcoded API_PATHS extracted from the
    Angular JS bundle. Less detail than an OpenAPI spec but still usable.
    """
    endpoints = []
    for name, (method, path) in KNOWN_API_PATHS.items():
        endpoints.append({
            "method": method,
            "path": "/" + path,
            "full_url": f"{API_GATEWAY_URL}/{path}",
            "summary": name.replace("_", " ").title(),
            "description": f"Source: Angular apiPath.ts constant '{name}'",
            "tags": [path.split("/")[0]],
            "parameters": [],
            "request_body_schema": None,
            "response_schema": None,
            "operation_id": name.lower(),
            "source": "angular_bundle",
        })
    return endpoints


def save_registry(spec: dict | None, endpoints: list[dict]) -> None:
    """Write api_registry.json with the parsed endpoints + raw spec info."""
    info = spec.get("info", {}) if spec else {}
    registry = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "target_url": TARGET_URL,
        "api_gateway_url": API_GATEWAY_URL,
        "api_title": info.get("title", "WB CSC Calendar API"),
        "api_version": info.get("version", "stage"),
        "source": "openapi_spec" if spec else "angular_bundle_paths",
        "total_endpoints": len(endpoints),
        "endpoints": endpoints,
    }
    REGISTRY_FILE.write_text(json.dumps(registry, indent=2))

    print(f"\n{'='*60}")
    print(f"  Saved {len(endpoints)} endpoints → {REGISTRY_FILE}")
    print(f"{'='*60}")

    # Group by tag for a clean summary
    by_tag: dict[str, list] = {}
    for ep in endpoints:
        tag = ep["tags"][0] if ep["tags"] else "untagged"
        by_tag.setdefault(tag, []).append(ep)

    for tag, eps in sorted(by_tag.items()):
        print(f"\n  [{tag}]")
        for ep in eps:
            print(f"    {ep['method']:<6} {ep['path']}")
            if ep["summary"]:
                print(f"           → {ep['summary']}")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    print("""
╔══════════════════════════════════════════════════════════╗
║         WB CSC Calendar — OpenAPI Spec Fetcher           ║
╠══════════════════════════════════════════════════════════╣
║  Fetches the full API spec in one authenticated request  ║
║  Output: api_registry.json                              ║
╚══════════════════════════════════════════════════════════╝
""")

    # Step 1: Get token
    print("  Step 1/3 — Loading auth token...")
    token = load_cached_token()
    if not token:
        token = reauthenticate()

    # Step 2: Fetch spec
    print(f"\n  Step 2/3 — Fetching OpenAPI spec from {API_GATEWAY_URL}...")
    spec = fetch_openapi_spec(token)

    if spec:
        info = spec.get("info", {})
        print(f"\n  API Title  : {info.get('title', 'N/A')}")
        print(f"  API Version: {info.get('version', 'N/A')}")
        print(f"  Paths found: {len(spec.get('paths', {}))}")
        endpoints = parse_openapi_to_registry(spec)
    else:
        print("\n  [!] OpenAPI spec not reachable — using known paths from Angular bundle.")
        print(f"      (Found {len(KNOWN_API_PATHS)} endpoints in JS source)")
        endpoints = build_registry_from_known_paths()

    # Step 3: Save
    print("\n  Step 3/3 — Saving registry...")
    save_registry(spec, endpoints)

    print(f"\n  Done! Run the agent next:")
    print(f"  uv run src/agent/wb_csc_agent.py\n")


if __name__ == "__main__":
    main()
