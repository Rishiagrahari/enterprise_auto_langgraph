"""
FastMCP Server: exposes all 5 enterprise tools over the MCP protocol.

Runs as a standalone process via stdio transport.
The Agent connects to this server using MCPServerStdio.

Test independently (verify it starts and lists tools):
    python src/mcp/server.py --test
"""
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv
from fastmcp import FastMCP
from sqlalchemy import create_engine, text

load_dotenv(override=True)

_WORKSPACE = Path(__file__).resolve().parents[2] / "workspace"
_WORKSPACE.mkdir(exist_ok=True)
_DB_URL = os.getenv("DB_URL", "sqlite:///./workspace/data.db")

mcp = FastMCP("enterprise-tools")


# ── SQL Tool ──────────────────────────────────────────────────────────────────

@mcp.tool()
def run_sql_query(query: str) -> str:
    """
    Execute a SQL SELECT query and return results as a JSON string.
    Only SELECT statements are allowed for safety.
    """
    if not query.strip().upper().startswith("SELECT"):
        return "Error: Only SELECT queries are allowed."
    try:
        engine = create_engine(_DB_URL)
        with engine.connect() as conn:
            result = conn.execute(text(query))
            rows = [dict(row._mapping) for row in result]
            return json.dumps(rows, default=str)
    except Exception as e:
        return f"SQL Error: {e}"


# ── REST Tool ─────────────────────────────────────────────────────────────────

@mcp.tool()
async def call_rest_api(method: str, url: str, headers: str = "{}", body: str = "{}") -> str:
    """
    Make an HTTP request to a REST API endpoint.
    method: GET, POST, PUT, PATCH, DELETE.
    headers: JSON string of headers.
    body: JSON string of request body.
    """
    import httpx
    allowed = {"GET", "POST", "PUT", "PATCH", "DELETE"}
    method = method.upper()
    if method not in allowed:
        return f"Error: method must be one of {allowed}"
    try:
        parsed_headers = json.loads(headers) if headers else {}
        parsed_body = json.loads(body) if body and method not in ("GET", "DELETE") else None
    except json.JSONDecodeError as e:
        return f"Error parsing JSON: {e}"
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.request(method=method, url=url, headers=parsed_headers, json=parsed_body)
            try:
                resp_body = response.json()
            except Exception:
                resp_body = response.text
            return json.dumps({"status_code": response.status_code, "body": resp_body}, default=str)
    except Exception as e:
        return f"HTTP Error: {e}"


# ── File Tools ────────────────────────────────────────────────────────────────

def _safe_path(relative_path: str) -> Path:
    resolved = (_WORKSPACE / relative_path).resolve()
    if not str(resolved).startswith(str(_WORKSPACE)):
        raise PermissionError("Access denied: path escapes workspace boundary.")
    return resolved


@mcp.tool()
def read_file(path: str) -> str:
    """Read a file from the workspace directory."""
    try:
        return _safe_path(path).read_text(encoding="utf-8")
    except PermissionError as e:
        return f"Permission Error: {e}"
    except FileNotFoundError:
        return f"Error: File '{path}' not found."
    except Exception as e:
        return f"Error: {e}"


@mcp.tool()
def write_file(path: str, content: str) -> str:
    """Write content to a file in the workspace directory."""
    try:
        target = _safe_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"File written: workspace/{path}"
    except PermissionError as e:
        return f"Permission Error: {e}"
    except Exception as e:
        return f"Error: {e}"


@mcp.tool()
def list_directory(path: str = "") -> str:
    """List files and folders inside the workspace directory."""
    try:
        target = _safe_path(path) if path else _WORKSPACE
        if not target.is_dir():
            return f"Error: '{path}' is not a directory."
        entries = [f"{'[DIR] ' if e.is_dir() else '      '}{e.name}" for e in sorted(target.iterdir())]
        return "\n".join(entries) if entries else "(empty directory)"
    except Exception as e:
        return f"Error: {e}"


# ── Shell Tool ────────────────────────────────────────────────────────────────

_ALLOWED_CMDS = {
    "python", "python3", "echo", "print", "ls", "dir",
    "cat", "type", "grep", "findstr", "ping",
    "pwd", "cd", "whoami", "hostname", "date", "time", "curl",
}
_BLOCKED = [
    "rm -rf", "rm -f", "del /f", "del /s", "format", "mkfs",
    "shutdown", "reboot", "poweroff", ":(){ :|:& };:", "sudo", "runas",
]


@mcp.tool()
def run_shell_command(command: str) -> str:
    """
    Run a sandboxed shell command. Allowed: echo, ls/dir, cat/type,
    python, grep, ping, curl, whoami. Dangerous commands are blocked.
    """
    import shlex
    lower = command.lower()
    for pat in _BLOCKED:
        if pat in lower:
            return f"Security Error: Blocked pattern '{pat}'"
    try:
        parts = shlex.split(command)
    except ValueError:
        parts = command.split()
    base = Path(parts[0]).name.lower().replace(".exe", "") if parts else ""
    if base not in _ALLOWED_CMDS:
        return f"Security Error: '{base}' not in allowed commands."
    try:
        import subprocess as sp
        result = sp.run(command, shell=True, capture_output=True, text=True,
                        cwd=str(_WORKSPACE), timeout=10)
        out = result.stdout + (f"\n[stderr]: {result.stderr}" if result.stderr.strip() else "")
        return out.strip() or "(no output)"
    except sp.TimeoutExpired:
        return "Error: Command timed out."
    except Exception as e:
        return f"Error: {e}"


# ── CodeGen Tool ──────────────────────────────────────────────────────────────

@mcp.tool()
async def generate_code(task: str, language: str = "python") -> str:
    """
    Generate code for a given task using an AI sub-agent.
    task: what the code should do.
    language: python, javascript, sql, bash, etc.
    """
    from agents import Agent, Runner
    from src.agent.model import get_model

    agent = Agent(
        name="CodeGenSubAgent",
        instructions=(
            "You are an expert code generator. Output ONLY the code block "
            "wrapped in triple backticks with the language tag. No prose."
        ),
        model=get_model(),
    )
    result = await Runner.run(agent, input=f"Language: {language}\nTask: {task}")
    return result.final_output


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    if "--test" in sys.argv:
        async def _test():
            tools = await mcp.list_tools()
            print(f"MCP Server registered {len(tools)} tools:")
            for t in tools:
                print(f"  - {t.name}: {t.description[:60] if t.description else ''}")
        asyncio.run(_test())
    else:
        mcp.run(transport="stdio")
