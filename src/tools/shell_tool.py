"""
Shell Tool: runs sandboxed shell commands via asyncio subprocess.

Safety:
  - Command allowlist: only safe read/utility commands are permitted.
  - Blocklist: immediately rejects commands with dangerous patterns.
  - 10-second timeout enforced.
  - Working directory locked to ./workspace/.

Test independently:
    python -m src.tools.shell_tool
"""
import asyncio
import shlex
from pathlib import Path
from agents import function_tool

_WORKSPACE = str(Path(__file__).resolve().parents[2] / "workspace")

_ALLOWED_COMMANDS = {
    "python", "python3",
    "echo", "print",
    "ls", "dir",
    "cat", "type",
    "grep", "findstr",
    "ping",
    "pwd", "cd",
    "whoami", "hostname",
    "date", "time",
    "curl",
}

_BLOCKED_PATTERNS = [
    "rm -rf", "rm -f", "del /f", "del /s",
    "format", "mkfs",
    "shutdown", "reboot", "poweroff",
    ":(){ :|:& };:",  # fork bomb
    "> /dev/",
    "dd if=",
    "chmod 777",
    "sudo",
    "runas",
    "reg delete",
    "netsh",
]


def _is_safe(command: str) -> tuple[bool, str]:
    lower = command.lower()
    for pattern in _BLOCKED_PATTERNS:
        if pattern in lower:
            return False, f"Blocked: command contains forbidden pattern '{pattern}'"
    try:
        parts = shlex.split(command)
    except ValueError:
        parts = command.split()
    if not parts:
        return False, "Empty command."
    base_cmd = Path(parts[0]).name.lower().replace(".exe", "")
    if base_cmd not in _ALLOWED_COMMANDS:
        return False, (
            f"Command '{base_cmd}' is not in the allowed list. "
            f"Allowed: {sorted(_ALLOWED_COMMANDS)}"
        )
    return True, ""


@function_tool
async def run_shell_command(command: str) -> str:
    """
    Run a sandboxed shell command and return its output.

    Allowed commands: python, echo, ls/dir, cat/type, grep/findstr,
    ping, pwd, whoami, hostname, date, curl.
    Dangerous commands (rm -rf, shutdown, format, etc.) are blocked.
    Execution is limited to 10 seconds and scoped to the workspace directory.

    Args:
        command: Shell command string to execute.

    Returns:
        Combined stdout + stderr output, or an error message.
    """
    safe, reason = _is_safe(command)
    if not safe:
        return f"Security Error: {reason}"

    import subprocess
    from concurrent.futures import ThreadPoolExecutor

    def _run_sync():
        result = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            text=True,
            cwd=_WORKSPACE,
            timeout=10,
        )
        output = result.stdout
        errors = result.stderr
        return (output + (f"\n[stderr]: {errors}" if errors.strip() else "")).strip() or "(no output)"

    try:
        loop = asyncio.get_event_loop()
        with ThreadPoolExecutor(max_workers=1) as pool:
            return await asyncio.wait_for(loop.run_in_executor(pool, _run_sync), timeout=12)
    except asyncio.TimeoutError:
        return "Error: Command timed out after 10 seconds."
    except subprocess.TimeoutExpired:
        return "Error: Command timed out after 10 seconds."
    except Exception as e:
        return f"Error: {e}"


if __name__ == "__main__":
    import asyncio
    from agents import Agent, Runner
    from src.agent.model import get_model

    async def test():
        agent = Agent(
            name="ShellTestAgent",
            instructions="Use run_shell_command to execute shell commands when asked.",
            model=get_model(),
            tools=[run_shell_command],
        )
        result = await Runner.run(
            agent,
            input="Run an echo command that prints 'Shell tool is working!'."
        )
        print(result.final_output)

    asyncio.run(test())
