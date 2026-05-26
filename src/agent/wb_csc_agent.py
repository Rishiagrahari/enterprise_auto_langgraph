"""
WB CSC Calendar Agent — natural language interface to the CSC Calendar API.

HOW IT WORKS:
    1. Loads api_registry.json (the 25 endpoints we fetched from OpenAPI spec)
    2. Puts the full endpoint list into the LLM's system prompt
       → LLM now "knows" every available endpoint, its method, path, parameters
    3. Exposes one tool: call_csc_api()
       → LLM calls this tool, picking the right endpoint for your question
    4. Tool makes authenticated HTTP request to the backend
       → Uses the exact auth headers discovered from the browser
    5. Returns real data → LLM formats it for you

EXAMPLE QUERIES:
    "Show me the calendar view for March 2026"
    "What filters are available?"
    "Get my user profile"
    "Show all events"
    "What titles have unconfirmed dates?"
    "Get the page data"

Run:
    uv run src/agent/wb_csc_agent.py
"""

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Sequence

import requests as http_requests
from agents import Agent, Runner, function_tool
from agents.tool import Tool
from dotenv import load_dotenv

load_dotenv(override=True)

# ── Config ────────────────────────────────────────────────────────────────────

API_GATEWAY_URL  = os.getenv("API_GATEWAY_URL", "https://cscalendar-api-stage.warnerbros.com")
TARGET_URL       = os.getenv("TARGET_URL", "https://cscalendar-stage.warnerbros.com")
TOKEN_CACHE_FILE = Path(os.getenv("TOKEN_CACHE_FILE", ".token_cache.json"))
REGISTRY_FILE    = Path("api_registry.json")
CSC_BASE_PATH    = "/csc"   # all endpoints are prefixed with /csc on the gateway

# ── LLM setup (provider switchable via LLM_PROVIDER in .env) ─────────────────

_here = Path(__file__).resolve().parent
sys.path.insert(0, str(_here))
from model import get_model  # noqa: E402
_model = get_model(os.getenv("CSC_MODEL"))

# ── Token management ──────────────────────────────────────────────────────────

def _load_token() -> str:
    """Load JWT from cache. Raises FileNotFoundError if file is missing or token is empty.

    No expiry check — the WB JWT uses a non-standard exp format that causes
    false positives on freshly-obtained tokens. The server returns 401 when
    the session is truly expired, which triggers browser re-login in call_csc_api.
    """
    if not TOKEN_CACHE_FILE.exists():
        raise FileNotFoundError(
            f"No token cache found at {TOKEN_CACHE_FILE}. "
            "Run: uv run src/agent/fetch_api_spec.py"
        )
    data = json.loads(TOKEN_CACHE_FILE.read_text())
    token = data.get("access_token", "")
    if not token:
        raise ValueError("Token cache is empty.")
    return token


def _auth_headers(token: str) -> dict:
    """
    The exact headers the Angular app sends to the API gateway.
    Discovered by intercepting live browser requests via Playwright.
    Key: header name is 'authorization' (lowercase), value is raw JWT — no 'Bearer' prefix.
    """
    return {
        "authorization": token,
        "accept": "application/json, text/plain, */*",
        "referer": TARGET_URL + "/",
        "origin": TARGET_URL,
        "user-agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/145.0.0.0 Safari/537.36"
        ),
    }


# ── Load registry & build system prompt ──────────────────────────────────────

def _load_registry() -> dict:
    if not REGISTRY_FILE.exists():
        raise FileNotFoundError(
            f"api_registry.json not found. Run: uv run src/agent/fetch_api_spec.py"
        )
    return json.loads(REGISTRY_FILE.read_text())


def _build_endpoint_reference(registry: dict) -> str:
    """
    Convert the registry into a compact text table the LLM can read.
    Keeps token usage low while giving the LLM everything it needs.
    """
    lines = ["Available API endpoints (base: /csc/*):\n"]
    for ep in registry["endpoints"]:
        lines.append(f"  {ep['method']:<6} {ep['path']}")
        if ep.get("parameters"):
            params = ", ".join(
                f"{p['name']}({'required' if p['required'] else 'optional'})"
                for p in ep["parameters"]
            )
            lines.append(f"         params: {params}")
        if ep.get("request_body_schema"):
            schema = ep["request_body_schema"]
            ref = schema.get("$ref", "")
            if ref:
                lines.append(f"         body: {ref.split('/')[-1]}")
        lines.append("")
    return "\n".join(lines)


# ── Smart response summarizer ─────────────────────────────────────────────────

def _extract_primitives(obj: dict) -> dict:
    """Return only the primitive (non-nested) fields from a dict."""
    return {
        k: v for k, v in obj.items()
        if isinstance(v, (str, int, float, bool)) or v is None
    }


def _summarize_list(items: list) -> str:
    """Summarize a list of dicts as a compact text table."""
    if not items:
        return "(empty list)"

    # Collect all primitive fields from first item to use as headers
    sample = _extract_primitives(items[0]) if isinstance(items[0], dict) else {}
    headers = list(sample.keys())

    if not headers:
        # Items aren't dicts — just stringify them
        return "\n".join(str(i) for i in items[:100])

    lines = [f"Total items: {len(items)}\n"]
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            lines.append(str(item))
            continue
        row = _extract_primitives(item)
        parts = [f"{k}: {row.get(k, '')}" for k in headers if k in row]
        lines.append(f"{i+1}. " + " | ".join(parts))

    return "\n".join(lines)


def _summarize_response(data) -> str:
    """
    Convert a parsed JSON API response into a compact, LLM-friendly summary.
    Handles: top-level list, dict with a list value, flat dict (single object).
    Falls back to truncated JSON if structure is unrecognised.
    """
    # Top-level list
    if isinstance(data, list):
        return _summarize_list(data)

    if isinstance(data, dict):
        # Look for a key that holds a list (titles, events, data, results, content, items…)
        list_keys = [k for k, v in data.items() if isinstance(v, list)]
        if list_keys:
            # Prefer the largest list
            best_key = max(list_keys, key=lambda k: len(data[k]))
            header = {k: v for k, v in data.items() if not isinstance(v, (list, dict))}
            summary_parts = []
            if header:
                summary_parts.append("Metadata: " + ", ".join(f"{k}={v}" for k, v in header.items()))
            summary_parts.append(f"\n{best_key}:\n" + _summarize_list(data[best_key]))
            return "\n".join(summary_parts)

        # Flat dict (single object like user profile)
        primitives = _extract_primitives(data)
        if primitives:
            return "\n".join(f"{k}: {v}" for k, v in primitives.items())

    # Fallback — truncated raw JSON
    raw = json.dumps(data, indent=2)
    if len(raw) > 8000:
        return raw[:8000] + "\n[truncated]"
    return raw


# ── The tool the LLM will call ────────────────────────────────────────────────

@function_tool
def call_csc_api(path: str, method: str | None = None, body: str | None = None) -> str:
    """
    Call any WB CSC Calendar API endpoint.

    Args:
        path: The endpoint path, optionally including query parameters.
              Examples:
                '/calendar-view'
                '/calendar-view?releaseDate=2026-03-01'
                '/title/details?titleId=123'
                '/user/profile'
              Do NOT include the /csc prefix — it is added automatically.
        method: HTTP method — GET, POST, PUT. Defaults to GET.
        body: JSON body for POST/PUT requests as a string.
              Examples: '{"titleId": 1}' or leave empty for GET requests.

    Returns:
        The API response as a JSON string (truncated to 4000 chars if very large).
    """
    if method is None:
        method = "GET"
    if body is None:
        body = ""

    # Ensure path starts with /
    if not path.startswith("/"):
        path = "/" + path

    # Split path and inline query string if present
    if "?" in path:
        path_part, qs = path.split("?", 1)
        from urllib.parse import parse_qs
        params = {k: v[0] for k, v in parse_qs(qs).items()}
    else:
        path_part = path
        params = {}

    url = f"{API_GATEWAY_URL}{CSC_BASE_PATH}{path_part}"

    try:
        token = _load_token()
    except Exception as e:
        return f"AUTH ERROR: {e}"

    headers = _auth_headers(token)

    payload = None
    if body and body.strip():
        try:
            payload = json.loads(body)
            headers["content-type"] = "application/json"
        except json.JSONDecodeError:
            pass

    try:
        resp = http_requests.request(
            method=method.upper(),
            url=url,
            headers=headers,
            params=params or None,
            json=payload,
            timeout=20,
        )
    except Exception as e:
        return f"REQUEST ERROR: {e}"

    if resp.status_code == 401:
        print("\n  [401 from server — re-authenticating...]\n")
        try:
            _here = Path(__file__).resolve().parent
            sys.path.insert(0, str(_here))
            import okta_auth  # noqa: PLC0415
            token = okta_auth.login_via_browser()
            okta_auth.save_token(token)  # persist so next message skips re-auth
            resp = http_requests.request(
                method=method.upper(),
                url=url,
                headers=_auth_headers(token),
                params=params or None,
                json=payload,
                timeout=20,
            )
            if resp.status_code == 401:
                return "ERROR 401 — Still unauthorized after re-auth. Run: uv run src/agent/fetch_api_spec.py"
        except Exception as reauth_err:
            return f"ERROR 401 — Re-auth failed: {reauth_err}"
    if resp.status_code == 403:
        return f"ERROR 403 — Forbidden. You may not have access to this endpoint.\n{resp.text[:300]}"

    # Parse and smartly summarize the response
    content_type = resp.headers.get("content-type", "")
    if "json" in content_type:
        try:
            data = resp.json()
            result = _summarize_response(data)
        except Exception:
            result = resp.text[:8000]
    else:
        result = resp.text[:8000]

    return f"HTTP {resp.status_code}\n\n{result}"


# ── Build the agent ───────────────────────────────────────────────────────────

def create_csc_agent() -> Agent:
    registry = _load_registry()
    endpoint_ref = _build_endpoint_reference(registry)

    system_prompt = f"""You are an intelligent assistant for the WB CSC (Content Sales Calendar) system.
You have access to the live CSC Calendar API and can answer questions by calling real endpoints.

API GATEWAY: {API_GATEWAY_URL}
AUTH: Token-based (handled automatically by the call_csc_api tool)

{endpoint_ref}

INSTRUCTIONS:
- When the user asks a question, identify the SINGLE best endpoint that answers it
- Call call_csc_api ONCE with the correct path, method, and parameters
- After receiving the API response, immediately summarize and present the answer — do NOT call the API again
- Interpret the JSON response and present the information clearly and concisely
- For date parameters, use format YYYY-MM-DD
- If an endpoint returns a lot of data, summarize the key points clearly — do NOT mention truncation or ask the user to request more data
- Present the data you received as the complete answer; if it seems partial, still give a useful summary
- If a request fails with 401, tell the user to re-authenticate
- Do NOT make up data — always call the API to get real information
- STOP after one tool call and one response — do not loop or retry unless the first call errored

HOW TO CALL ENDPOINTS (ALWAYS include all three parameters):
- GET with no params:  call_csc_api(path="/user/profile", method="GET", body="")
- GET with params:     call_csc_api(path="/calendar-view?releaseDate=2026-03-01", method="GET", body="")
- GET with params:     call_csc_api(path="/title/details?titleId=123", method="GET", body="")
- POST with body:      call_csc_api(path="/search", method="POST", body="{{}}")

IMPORTANT: ALWAYS pass method and body arguments explicitly — even for GET requests use body=""
IMPORTANT: NEVER say a task is beyond your capabilities. You MUST always call the tool and report what it returns.

DISTRIBUTOR CODES (use these exact codes in API calls):
- WB  = Warner Bros.
- PMT = Paramount
- UNI = Universal
- DIS = Disney
- SON = Sony
- FOX = 20th Century Studios / Fox (also known as 20th Century Fox)

USER ALIAS MAPPING (translate user language to distributor codes):
- "Fox", "20th Century Fox", "20th Century Studios" → FOX
- "Disney", "Marvel", "Pixar", "Lucasfilm", "National Geographic" → DIS
- "Warner", "Warner Bros", "WB", "HBO Films" → WB
- "Paramount", "MTV Films", "Nickelodeon Movies" → PMT
- "Universal", "Focus Features", "DreamWorks", "Illumination" → UNI
- "Sony", "Columbia", "TriStar", "Screen Gems" → SON

For search/filter by distributor, pass the code as a query param, e.g.:
  call_csc_api(path="/title-view", method="GET", body="")  then filter client-side, OR
  call_csc_api(path="/search?distributor=FOX", method="GET", body="")

ENDPOINT TIPS:
- /calendar-view              → main calendar (params: releaseDate, scrollFlag, scrollPast)
- /user/profile               → current user info
- /filter                     → available filter options
- /search                     → search for titles
- /title-view                 → list of all titles
- /event-data                 → all calendar events
- /assumptions                → view current assumptions
- /audit?titleId=123          → change history for a title (replace 123 with real ID)
- /title/details?titleId=123  → details of a specific title
"""

    tools: Sequence[Tool] = [call_csc_api]
    return Agent(
        name="WB_CSC_Agent",
        instructions=system_prompt,
        model=_model,
        tools=list(tools),
    )


# ── Standalone entry point (CLI) ──────────────────────────────────────────────

async def chat_loop(agent: Agent) -> None:
    print("""
╔══════════════════════════════════════════════════════════╗
║          WB CSC Calendar Agent — Ready                   ║
╠══════════════════════════════════════════════════════════╣
║  Ask questions about the CSC Calendar in plain English.  ║
║  Type 'quit' or 'exit' to stop.                         ║
╚══════════════════════════════════════════════════════════╝

Examples:
  "Show me the calendar view for March 2026"
  "What filters are available?"
  "Get my user profile"
  "Show all events"
  "List all titles"
""")

    history: list[dict] = []

    while True:
        try:
            user_input = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye.")
            break

        if not user_input:
            continue
        if user_input.lower() in ("quit", "exit", "q"):
            print("Goodbye.")
            break

        history.append({"role": "user", "content": user_input})
        trimmed = history[-6:]

        print("Agent: ", end="", flush=True)
        try:
            result = await Runner.run(agent, input=trimmed, max_turns=10)
            response = result.final_output or "(no response)"
            print(response)
            history.append({"role": "assistant", "content": response})
        except Exception as e:
            err = str(e)
            response = (
                "I got partway through answering but ran out of reasoning steps. "
                "Try rephrasing as a simpler question."
                if "Max turns" in err or "max_turns" in err.lower()
                else f"Error: {err}"
            )
            print(response)
            history.append({"role": "assistant", "content": response})

        print()


if __name__ == "__main__":
    async def main() -> None:
        try:
            _load_token()
            print("  Auth token loaded.")
        except Exception as e:
            print(f"\n[!] {e}")
            sys.exit(1)
        await chat_loop(create_csc_agent())

    asyncio.run(main())
