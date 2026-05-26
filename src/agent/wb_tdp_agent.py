"""
WB Theatrical Distribution Portal (TDP) Agent — natural language interface.

HOW IT WORKS:
    1. Loads tdp_api_registry.json (endpoints discovered by fetch_tdp_api_spec.py)
    2. Puts the full endpoint list into the LLM's system prompt
    3. Exposes one tool: call_tdp_api()
       -> LLM calls this tool, picking the right endpoint for your question
    4. Tool makes authenticated HTTP request to the TDP backend
       -> Uses the same Okta auth flow as CSC (separate token cache)
    5. Returns real data -> LLM formats it for you

EXAMPLE QUERIES:
    "Show me the list of theatrical titles"
    "Get my user profile on TDP"
    "What titles are releasing this month?"

Run:
    uv run src/agent/wb_tdp_agent.py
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

TDP_TARGET_URL      = os.getenv("TDP_TARGET_URL", "https://tdp-dev.warnerbros.com")
TDP_API_GATEWAY_URL = os.getenv("TDP_API_GATEWAY_URL", "")
TDP_TOKEN_CACHE     = Path(os.getenv("TDP_TOKEN_CACHE_FILE", ".tdp_token_cache.json"))
TDP_BASE_PATH       = os.getenv("TDP_BASE_PATH", "")
REGISTRY_FILE       = Path("tdp_api_registry.json")

# ── LLM setup (provider switchable via LLM_PROVIDER in .env) ─────────────────

_here = Path(__file__).resolve().parent
sys.path.insert(0, str(_here))
from model import get_model  # noqa: E402

_model = get_model(os.getenv("CSC_MODEL"))


# ── Token management ──────────────────────────────────────────────────────────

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
        return

    email_input.fill(email)
    page.wait_for_timeout(500)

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
                btn.click()
                return
        except PwTimeout:
            continue

    email_input.press("Enter")


def _load_token() -> str:
    """Load TDP JWT from its dedicated cache file."""
    if not TDP_TOKEN_CACHE.exists():
        raise FileNotFoundError(
            f"No TDP token cache found at {TDP_TOKEN_CACHE}. "
            "Run: uv run src/agent/fetch_tdp_api_spec.py"
        )
    data = json.loads(TDP_TOKEN_CACHE.read_text())
    token = data.get("access_token", "")
    if not token:
        raise ValueError("TDP token cache is empty.")
    return token


def _auth_headers(token: str) -> dict:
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


# ── Load registry & build system prompt ──────────────────────────────────────

def _load_registry() -> dict:
    if not REGISTRY_FILE.exists():
        raise FileNotFoundError(
            "tdp_api_registry.json not found. "
            "Run: uv run src/agent/fetch_tdp_api_spec.py"
        )
    return json.loads(REGISTRY_FILE.read_text())


def _build_endpoint_reference(registry: dict) -> str:
    base = registry.get("base_path", TDP_BASE_PATH) or ""
    lines = [f"Available API endpoints (base: {base or '/'}*):\n"]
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


def _get_api_gateway(registry: dict) -> str:
    """Resolve the API gateway URL from registry or env."""
    return TDP_API_GATEWAY_URL or registry.get("api_gateway_url", TDP_TARGET_URL)


# ── Smart response summarizer ─────────────────────────────────────────────────

def _extract_primitives(obj: dict) -> dict:
    return {
        k: v for k, v in obj.items()
        if isinstance(v, (str, int, float, bool)) or v is None
    }


def _summarize_list(items: list) -> str:
    if not items:
        return "(empty list)"

    sample = _extract_primitives(items[0]) if isinstance(items[0], dict) else {}
    headers = list(sample.keys())

    if not headers:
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
    if isinstance(data, list):
        return _summarize_list(data)

    if isinstance(data, dict):
        list_keys = [k for k, v in data.items() if isinstance(v, list)]
        if list_keys:
            best_key = max(list_keys, key=lambda k: len(data[k]))
            header = {k: v for k, v in data.items() if not isinstance(v, (list, dict))}
            summary_parts = []
            if header:
                summary_parts.append("Metadata: " + ", ".join(f"{k}={v}" for k, v in header.items()))
            summary_parts.append(f"\n{best_key}:\n" + _summarize_list(data[best_key]))
            return "\n".join(summary_parts)

        primitives = _extract_primitives(data)
        if primitives:
            return "\n".join(f"{k}: {v}" for k, v in primitives.items())

    raw = json.dumps(data, indent=2)
    if len(raw) > 8000:
        return raw[:8000] + "\n[truncated]"
    return raw


# ── Registry-level gateway URL (resolved once at import) ─────────────────────

_registry_cache: dict | None = None


def _get_registry() -> dict:
    global _registry_cache
    if _registry_cache is None:
        _registry_cache = _load_registry()
    return _registry_cache


# ── The tool the LLM will call ────────────────────────────────────────────────

@function_tool
def call_tdp_api(path: str, method: str | None = None, body: str | None = None) -> str:
    """
    Call any WB Theatrical Distribution Portal API endpoint.

    Args:
        path: The endpoint path, optionally including query parameters.
              Examples:
                '/titles'
                '/user/profile'
                '/titles?releaseDate=2026-03-01'
              Do NOT include the base path prefix — it is added automatically.
        method: HTTP method — GET, POST, PUT. Defaults to GET.
        body: JSON body for POST/PUT requests as a string.
              Leave empty for GET requests.

    Returns:
        The API response as a summarized string.
    """
    if method is None:
        method = "GET"
    if body is None:
        body = ""

    registry = _get_registry()
    api_gateway = _get_api_gateway(registry)
    base_path = registry.get("base_path", TDP_BASE_PATH) or ""

    if not path.startswith("/"):
        path = "/" + path

    if "?" in path:
        path_part, qs = path.split("?", 1)
        from urllib.parse import parse_qs
        params = {k: v[0] for k, v in parse_qs(qs).items()}
    else:
        path_part = path
        params = {}

    url = f"{api_gateway}{base_path}{path_part}"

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
        print("\n  [401 from TDP server — re-authenticating...]\n")
        try:
            import okta_auth  # noqa: PLC0415
            token = okta_auth.login_via_browser(
                target_url=TDP_TARGET_URL,
                pre_login_callback=_tdp_pre_login,
            )
            okta_auth.save_token(token, cache_file=TDP_TOKEN_CACHE)
            resp = http_requests.request(
                method=method.upper(),
                url=url,
                headers=_auth_headers(token),
                params=params or None,
                json=payload,
                timeout=20,
            )
            if resp.status_code == 401:
                return "ERROR 401 — Still unauthorized after re-auth. Run: uv run src/agent/fetch_tdp_api_spec.py"
        except Exception as reauth_err:
            return f"ERROR 401 — Re-auth failed: {reauth_err}"

    if resp.status_code == 403:
        return f"ERROR 403 — Forbidden. You may not have access to this endpoint.\n{resp.text[:300]}"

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

def create_tdp_agent() -> Agent:
    registry = _get_registry()
    endpoint_ref = _build_endpoint_reference(registry)
    api_gateway = _get_api_gateway(registry)

    system_prompt = f"""You are an intelligent assistant for the WB Theatrical Distribution Portal (TDP).
You have access to the live TDP API and can answer questions by calling real endpoints.

API GATEWAY: {api_gateway}
AUTH: Token-based (handled automatically by the call_tdp_api tool)

{endpoint_ref}

INSTRUCTIONS:
- When the user asks a question, identify the SINGLE best endpoint that answers it
- Call call_tdp_api ONCE with the correct path, method, and parameters
- After receiving the API response, immediately summarize and present the answer — do NOT call the API again
- Interpret the JSON response and present the information clearly and concisely
- For date parameters, use format YYYY-MM-DD
- If an endpoint returns a lot of data, summarize the key points clearly — do NOT mention truncation
- Present the data you received as the complete answer
- If a request fails with 401, tell the user to re-authenticate
- Do NOT make up data — always call the API to get real information
- STOP after one tool call and one response — do not loop or retry unless the first call errored

HOW TO CALL ENDPOINTS (ALWAYS include all three parameters):
- GET with no params:  call_tdp_api(path="/user/profile", method="GET", body="")
- GET with params:     call_tdp_api(path="/titles?year=2026", method="GET", body="")
- POST with body:      call_tdp_api(path="/search", method="POST", body="{{}}")

IMPORTANT: ALWAYS pass method and body arguments explicitly — even for GET requests use body=""
IMPORTANT: NEVER say a task is beyond your capabilities. You MUST always call the tool and report what it returns.
"""

    tools: Sequence[Tool] = [call_tdp_api]
    return Agent(
        name="WB_TDP_Agent",
        instructions=system_prompt,
        model=_model,
        tools=list(tools),
    )


# ── Standalone entry point (CLI) ──────────────────────────────────────────────

async def chat_loop(agent: Agent) -> None:
    print("""
+----------------------------------------------------------+
|     WB Theatrical Distribution Portal Agent -- Ready      |
+----------------------------------------------------------+
|  Ask questions about the TDP in plain English.            |
|  Type 'quit' or 'exit' to stop.                          |
+----------------------------------------------------------+

Examples:
  "Show me all theatrical titles"
  "Get my user profile"
  "What titles are releasing this month?"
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
            print("  TDP auth token loaded.")
        except Exception as e:
            print(f"\n[!] {e}")
            sys.exit(1)
        await chat_loop(create_tdp_agent())

    asyncio.run(main())
