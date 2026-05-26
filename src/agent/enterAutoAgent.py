"""
Enterprise Automation Agent — main entry point.

Routes between:
  • File workspace tools  (read_file, all_files)
  • WB CSC Calendar agent (handoff) — any CSC / calendar / titles question
  • WB Theatrical Portal agent (handoff) — any TDP / theatrical distribution question

Run:
    uv run src/agent/enterAutoAgent.py
"""

import asyncio
import sys
from pathlib import Path

# Make sure sibling modules (wb_csc_agent, etc.) are importable
sys.path.insert(0, str(Path(__file__).resolve().parent))

import gradio as gr
import uvicorn
from agents import Agent, Runner, function_tool
from agents.stream_events import (
    RawResponsesStreamEvent,
    RunItemStreamEvent,
)
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.sessions import SessionMiddleware
import os

from model import get_model
from wb_csc_agent import create_csc_agent
from wb_tdp_agent import create_tdp_agent
from csc_agentic_agent import run_goal as _run_agentic_goal
from authForFastApi import (
    build_login_url,
    build_logout_url,
    exchange_code_for_token,
    get_session_user,
    _decode_token,
)

load_dotenv(override=True)

# ── LLM setup (provider switchable via LLM_PROVIDER in .env) ──────────────────

_groq_model = get_model(os.getenv("OPENAI_MODEL"))

# ── Workspace tools ───────────────────────────────────────────────────────────

_WORKSPACE = Path(__file__).resolve().parents[2] / "workspace"


@function_tool
def read_file(file: str) -> str:
    """Read a file from the workspace and return its content.

    Args:
        file: Name of the file to read (e.g. 'notes.txt').
    """
    try:
        available = [f.name for f in _WORKSPACE.iterdir()]
        if file not in available:
            return f"Error: '{file}' not found. Available files: {', '.join(available)}"
        return (_WORKSPACE / file).read_text()
    except Exception as e:
        return f"Error reading file: {e}"
@function_tool
def write_file(file: str, content: str) -> str:
    """Write a file to the workspace and return its content.
    Args:
        file: Name of the file to write (e.g. 'notes.txt').
        content: Content of the file to write.
    """
    try:
        (_WORKSPACE / file).write_text(content)
        return f"File written successfully: workspace/{file}"
    except Exception as e:
        return f"Error writing file: {e}"
    
@function_tool
def all_files(path: str = "") -> str:
    """List every file in the workspace directory."""
    try:
        return "\n".join(f.name for f in _WORKSPACE.iterdir()) or "(workspace is empty)"
    except Exception as e:
        return f"Error listing workspace: {e}"


# ── Build agents ──────────────────────────────────────────────────────────────

# Specialist: WB CSC Calendar (created once, reused for every request)
_csc_agent = create_csc_agent()

# Specialist: WB Theatrical Distribution Portal (created once, reused)
try:
    _tdp_agent = create_tdp_agent()
except FileNotFoundError:
    _tdp_agent = None
    print("  [WARN] TDP agent disabled — tdp_api_registry.json not found.")
    print("         Run: uv run src/agent/fetch_tdp_api_spec.py")


_AGENTIC_KEYWORDS = (
    "conflict", "prioritize", "priority", "roadmap", "trend", "analyse", "analyze",
    "changes", "updated", "new release", "detect", "preparation", "compare",
    "identify", "pattern", "insights", "planning", "schedule overview",
)

def _is_agentic_goal(query: str) -> bool:
    """Return True if the query needs multi-step agentic reasoning."""
    q = query.lower()
    return any(kw in q for kw in _AGENTIC_KEYWORDS)


@function_tool
async def ask_csc_calendar(query: str) -> str:
    """Ask the WB CSC Calendar specialist any question about the CSC system.

    Use this for ALL questions about:
    - CSC Calendar events, calendar view, titles
    - Warner Bros. Content Sales Calendar data
    - User profile on the CSC system
    - Filter options, title details, search
    - Anything involving the live CSC API
    - Complex goals like: detect conflicts, prioritize events, analyze trends,
      generate roadmaps, identify changes

    Args:
        query: The full question or request to send to the CSC Calendar specialist.
    """
    try:
        if _is_agentic_goal(query):
            # Route to the full agentic loop (planner → executor → reflector)
            return await _run_agentic_goal(query, verbose=False)
        else:
            # Simple data query — fast single-step path
            result = await Runner.run(_csc_agent, input=query, max_turns=8)
            return result.final_output or "(no response from CSC agent)"
    except Exception as e:
        err = str(e)
        if "max_turns" in err.lower() or "Max turns" in err:
            return (
                "The CSC Calendar specialist could not complete the request in time. "
                "Try asking a simpler or more specific question, e.g. "
                "'Show calendar view for this week' or 'Get my user profile'."
            )
        return f"CSC agent error: {err}"


@function_tool
async def ask_tdp_portal(query: str) -> str:
    """Ask the WB Theatrical Distribution Portal specialist any question about TDP.

    Use this for ALL questions about:
    - Theatrical distribution titles, releases, scheduling
    - WB Theatrical Portal data, movies in theatrical distribution
    - User profile on the TDP system
    - Anything involving the live TDP API
    - Any question mentioning "theatrical portal", "TDP", "theatrical distribution"

    Args:
        query: The full question or request to send to the TDP specialist.
    """
    if _tdp_agent is None:
        return (
            "The TDP agent is not available — tdp_api_registry.json has not been created yet. "
            "Run: uv run src/agent/fetch_tdp_api_spec.py"
        )
    try:
        result = await Runner.run(_tdp_agent, input=query, max_turns=8)
        return result.final_output or "(no response from TDP agent)"
    except Exception as e:
        err = str(e)
        if "max_turns" in err.lower() or "Max turns" in err:
            return (
                "The TDP specialist could not complete the request in time. "
                "Try asking a simpler or more specific question."
            )
        return f"TDP agent error: {err}"


_MAIN_PROMPT = """You are an enterprise automation assistant.

You have five tools:

1. all_files — list files in the local workspace directory
2. read_file — read a specific file from the workspace
3. write_file — write content to a file in the workspace
4. ask_csc_calendar — ask the WB CSC Calendar specialist anything about:
   - Simple queries: titles, events, calendar view, user profile, filters, search
   - Complex goals: detect date conflicts, prioritize upcoming events, analyze trends,
     generate preparation roadmaps, identify calendar changes/updates
5. ask_tdp_portal — ask the WB Theatrical Distribution Portal specialist anything about:
   - Theatrical distribution titles, releases, scheduling
   - TDP system data, user profile, search
   - Anything related to the Theatrical Portal (TDP)

ROUTING RULES:
- User asks to list workspace files → use all_files
- User asks to read a file → use read_file
- User asks to save / write / create a file → use write_file
- User asks about CSC calendar, content sales calendar, events, WB calendar data → call ask_csc_calendar ONCE
- User asks about theatrical portal, TDP, theatrical distribution, theatrical releases → call ask_tdp_portal ONCE
- If user asks to fetch data AND save it to a file → call the right specialist first, then write_file with the result
- Do NOT answer CSC/TDP questions from your own knowledge — always call the appropriate specialist
- For general questions, answer from your own knowledge
- If a tool returns an error → relay the message to the user and STOP, do NOT retry

Keep responses clear and concise."""

_main_agent = Agent(
    name="EnterpriseAutoAgent",
    instructions=_MAIN_PROMPT,
    model=_groq_model,
    tools=[read_file, write_file, all_files, ask_csc_calendar, ask_tdp_portal],
)


# ── Gradio streaming handler ──────────────────────────────────────────────────

def _extract_content(content) -> str:
    """Flatten Gradio's content field — handles plain strings and list-of-blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            block.get("text", "") if isinstance(block, dict) else str(block)
            for block in content
        )
    return str(content) if content is not None else ""


def _build_messages(msg: str, history: list) -> list[dict]:
    """Convert Gradio history to OpenAI message list, capped at last 6 entries."""
    messages: list[dict] = []
    for h in (history or []):
        if isinstance(h, dict):
            role = h.get("role", "user")
            content = _extract_content(h.get("content", ""))
            if content:
                messages.append({"role": role, "content": content})
        elif isinstance(h, (list, tuple)) and len(h) == 2:
            user_part, assistant_part = h
            if user_part:
                messages.append({"role": "user", "content": str(user_part)})
            if assistant_part:
                messages.append({"role": "assistant", "content": str(assistant_part)})
    messages.append({"role": "user", "content": msg})
    # Trim to prevent Groq's safety filter from blocking requests
    return messages[-6:]


async def run_agent(msg: str, history: list):
    """
    Async generator — yields partial text so Gradio streams word-by-word.
    Shows status lines for tool calls and agent handoffs.
    """
    messages = _build_messages(msg, history)
    accumulated = ""
    status = ""

    try:
        stream = Runner.run_streamed(_main_agent, input=messages, max_turns=10)

        async for event in stream.stream_events():

            # ── Text delta from the LLM ────────────────────────────────────
            if isinstance(event, RawResponsesStreamEvent):
                data = event.data
                # Chat Completions API: chunks have a 'choices' list
                if hasattr(data, "choices") and data.choices:
                    for choice in data.choices:
                        delta = getattr(choice.delta, "content", None) or ""
                        if delta:
                            accumulated += delta
                            yield status + accumulated
                # Responses API: text arrives as a plain 'delta' string
                elif hasattr(data, "delta") and isinstance(data.delta, str) and data.delta:
                    accumulated += data.delta
                    yield status + accumulated

            # ── Tool call / item completion ────────────────────────────────
            elif isinstance(event, RunItemStreamEvent):
                item = event.item
                item_type = str(getattr(item, "type", ""))
                if "tool_call" in item_type:
                    tool_name = (
                        getattr(item, "name", None)
                        or getattr(item, "tool_name", None)
                        or "tool"
                    )
                    status = f"*[Calling: {tool_name}...]*\n\n"
                    yield status + accumulated
                elif "message_output" in item_type:
                    # Message completed — clear the status badge
                    status = ""

        # Final clean output (may differ from streamed chunks in edge cases)
        final = stream.final_output
        if final:
            yield final
        elif accumulated:
            yield accumulated
        else:
            yield "(no response)"

    except Exception as e:
        err = str(e)
        if "Max turns" in err or "max_turns" in err.lower():
            yield (
                accumulated
                or "I ran out of reasoning steps. Try rephrasing your question more simply."
            )
        else:
            yield f"Error: {err}"


# ── Gradio UI ─────────────────────────────────────────────────────────────────

with gr.Blocks(title="Enterprise Auto Agent") as demo:
    gr.Markdown("## Enterprise Auto Agent")
    gr.Markdown(
        "Ask about **workspace files**, **WB CSC Calendar**, or **WB Theatrical Portal** data. "
        "The agent will route your question automatically."
    )
    gr.ChatInterface(run_agent)


# ── FastAPI wrapper with Keycloak SSO ─────────────────────────────────────────

# Paths that skip auth check (login flow + Gradio internals)
_PUBLIC_PATHS = {"/login", "/callback", "/logout", "/favicon.ico"}
_PUBLIC_PREFIXES = ("/_", "/static", "/assets", "/theme", "/queue/status")


class KeycloakAuthMiddleware(BaseHTTPMiddleware):
    """
    Checks every request for a valid session cookie.
    Unauthenticated users are redirected to Keycloak login.
    Login/callback/static paths are always allowed through.
    """
    async def dispatch(self, request: Request, call_next):
        path = request.url.path

        # Always allow public paths and Gradio's internal routes
        if path in _PUBLIC_PATHS or any(path.startswith(p) for p in _PUBLIC_PREFIXES):
            return await call_next(request)

        # Check session
        user = get_session_user(request)
        if not user:
            return RedirectResponse(url="/login")

        return await call_next(request)


def create_app() -> FastAPI:
    app = FastAPI(title="Enterprise Auto Agent", docs_url=None, redoc_url=None)

    # ── Middleware (order matters: last added = outermost = runs first) ────────
    app.add_middleware(KeycloakAuthMiddleware)          # runs 2nd — checks session
    app.add_middleware(
        SessionMiddleware,
        secret_key=os.getenv("SESSION_SECRET", "change-me-in-production"),
        session_cookie="enterprise_session",
        max_age=3600 * 8,   # 8 hours
        https_only=False,   # set True in production with HTTPS
    )

    # ── Auth routes ────────────────────────────────────────────────────────────

    @app.get("/login")
    async def login(request: Request):
        """Redirect browser to Keycloak login page."""
        return RedirectResponse(url=build_login_url())

    @app.get("/callback")
    async def callback(request: Request, code: str = None, error: str = None):
        """
        Keycloak redirects here after login.
        Exchange the auth code for a JWT and store user info in session.
        """
        if error or not code:
            return RedirectResponse(url="/login")

        try:
            tokens      = exchange_code_for_token(code)
            access_token = tokens["access_token"]
            user_info   = _decode_token(access_token)

            request.session["user"] = {
                "username": user_info.get("preferred_username", "user"),
                "email":    user_info.get("email", ""),
                "name":     user_info.get("name", ""),
                "roles":    user_info.get("realm_access", {}).get("roles", []),
                "token":    access_token,
            }
            print(f"  [SSO] Logged in: {user_info.get('preferred_username')}")
            return RedirectResponse(url="/")

        except Exception as e:
            print(f"  [SSO] Login error: {e}")
            return RedirectResponse(url="/login")

    @app.get("/logout")
    async def logout(request: Request):
        """Clear session and redirect to Keycloak logout."""
        username = request.session.get("user", {}).get("username", "?")
        request.session.clear()
        print(f"  [SSO] Logged out: {username}")
        return RedirectResponse(url=build_logout_url())

    @app.get("/me")
    async def me(request: Request):
        """Returns current logged-in user info (useful for debugging)."""
        user = get_session_user(request)
        if not user:
            return {"error": "not authenticated"}
        return {k: v for k, v in user.items() if k != "token"}

    # ── Mount Gradio at root ───────────────────────────────────────────────────
    app = gr.mount_gradio_app(app, demo, path="/")
    return app


if __name__ == "__main__":
    PORT = 7861
    print(f"""
╔══════════════════════════════════════════════════════════╗
║          Enterprise Auto Agent — SSO Protected           ║
╠══════════════════════════════════════════════════════════╣
║  URL      : http://localhost:{PORT}                         ║
║  Auth     : Keycloak SSO (enterpriseAutomation realm)    ║
║  Login    : http://localhost:{PORT}/login                   ║
║  Logout   : http://localhost:{PORT}/logout                  ║
║  Whoami   : http://localhost:{PORT}/me                      ║
╚══════════════════════════════════════════════════════════╝
""")
    uvicorn.run(create_app(), host="0.0.0.0", port=PORT, log_level="warning")
