"""
File Tool: read, write, and list files scoped to the ./workspace/ directory.

Path traversal (../) is blocked. All operations are limited to the workspace.

Test independently:
    python -m src.tools.file_tool
"""
import os
from pathlib import Path
from agents import function_tool

_WORKSPACE = Path(__file__).resolve().parents[2] / "workspace"
_WORKSPACE.mkdir(exist_ok=True)


def _safe_path(relative_path: str) -> Path:
    """Resolve path and ensure it stays within workspace."""
    resolved = (_WORKSPACE / relative_path).resolve()
    if not str(resolved).startswith(str(_WORKSPACE)):
        raise PermissionError(f"Access denied: path escapes workspace boundary.")
    return resolved


@function_tool
def read_file(path: str) -> str:
    """
    Read a file from the workspace directory.

    Args:
        path: Relative path inside workspace, e.g. 'report.txt' or 'data/output.csv'.

    Returns:
        File contents as a string, or an error message.
    """
    try:
        return _safe_path(path).read_text(encoding="utf-8")
    except PermissionError as e:
        return f"Permission Error: {e}"
    except FileNotFoundError:
        return f"Error: File '{path}' not found in workspace."
    except Exception as e:
        return f"Error: {e}"


@function_tool
def write_file(path: str, content: str) -> str:
    """
    Write content to a file in the workspace directory. Creates parent dirs if needed.

    Args:
        path:    Relative path inside workspace, e.g. 'output/result.txt'.
        content: Text content to write.

    Returns:
        Success message or error.
    """
    try:
        target = _safe_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"File written successfully: workspace/{path}"
    except PermissionError as e:
        return f"Permission Error: {e}"
    except Exception as e:
        return f"Error: {e}"


@function_tool
def list_directory(path: str = "") -> str:
    """
    List files and folders in a workspace directory.

    Args:
        path: Relative path inside workspace (empty string means root of workspace).

    Returns:
        Newline-separated list of entries, or an error message.
    """
    try:
        target = _safe_path(path) if path else _WORKSPACE
        if not target.is_dir():
            return f"Error: '{path}' is not a directory."
        entries = [f"{'[DIR] ' if e.is_dir() else '      '}{e.name}" for e in sorted(target.iterdir())]
        return "\n".join(entries) if entries else "(empty directory)"
    except PermissionError as e:
        return f"Permission Error: {e}"
    except Exception as e:
        return f"Error: {e}"


if __name__ == "__main__":
    import asyncio
    from agents import Agent, Runner
    from src.agent.model import get_model

    async def test():
        agent = Agent(
            name="FileTestAgent",
            instructions="Use file tools to manage files in the workspace.",
            model=get_model(),
            tools=[read_file, write_file, list_directory],
        )
        result = await Runner.run(
            agent,
            input="Write a file called hello.txt with the content 'Hello from the file tool!', then read it back."
        )
        print(result.final_output)

    asyncio.run(test())
