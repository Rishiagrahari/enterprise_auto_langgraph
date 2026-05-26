"""
Memory system for the Agentic CSC Agent.

Three tiers:
  STM  (Short-Term Memory)  — current session, in-process dict, cleared on exit
  Work (Working Memory)     — active scratchpad: current task + last observation
  LTM  (Long-Term Memory)   — persisted to .agent_memory.json across sessions

LTM stores:
  - API response snapshots (for change detection)
  - Past goal outcomes
  - Known conflict/trend patterns
"""

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LTM_FILE = Path(os.getenv("AGENT_MEMORY_FILE", ".agent_memory.json"))


# ── Long-Term Memory helpers ──────────────────────────────────────────────────

def _load_ltm() -> dict:
    if LTM_FILE.exists():
        try:
            return json.loads(LTM_FILE.read_text())
        except Exception:
            pass
    return {"snapshots": {}, "past_goals": [], "known_patterns": []}


def _save_ltm(data: dict) -> None:
    LTM_FILE.write_text(json.dumps(data, indent=2, default=str))


def _hash(data: Any) -> str:
    return hashlib.md5(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


# ── AgentMemory class ─────────────────────────────────────────────────────────

class AgentMemory:
    """
    Unified memory manager for one agent run.

    Usage:
        mem = AgentMemory(goal="detect date conflicts")
        mem.add_observation(task_id="T1", tool="call_csc_api", output={...})
        mem.set_working(task_id="T2", reasoning="need to compare dates")
        context = mem.get_context()   # inject into LLM prompts
        mem.finalize(outcome="3 conflicts found")
    """

    def __init__(self, goal: str):
        self.goal        = goal
        self.started_at  = datetime.now(timezone.utc).isoformat()
        self.iteration   = 0

        # STM — everything that happened this run
        self._stm: dict = {
            "goal":         goal,
            "tasks":        [],        # list of {id, description, status}
            "observations": [],        # list of {task_id, tool, facts, error}
            "reflections":  [],        # list of {iteration, verdict, reasoning}
        }

        # Working memory — current step context
        self._work: dict = {
            "current_task":      None,
            "last_observation":  None,
            "reasoning_notes":   "",
        }

        # Load LTM from disk
        self._ltm = _load_ltm()

    # ── Task management ───────────────────────────────────────────────────────

    def set_tasks(self, tasks: list[dict]) -> None:
        """Replace task queue with a new plan. Each task: {id, description, tool_hint}"""
        self._stm["tasks"] = [
            {**t, "status": "pending"} for t in tasks
        ]

    def mark_task(self, task_id: str, status: str) -> None:
        for t in self._stm["tasks"]:
            if t["id"] == task_id:
                t["status"] = status
                break

    def pending_tasks(self) -> list[dict]:
        return [t for t in self._stm["tasks"] if t["status"] == "pending"]

    def all_tasks(self) -> list[dict]:
        return self._stm["tasks"]

    # ── Observations ──────────────────────────────────────────────────────────

    def add_observation(
        self,
        task_id: str,
        tool: str,
        output: Any,
        facts: str = "",
        error: str = "",
    ) -> None:
        self._stm["observations"].append({
            "task_id":   task_id,
            "tool":      tool,
            "output":    str(output)[:2000],   # cap raw output
            "facts":     facts,
            "error":     error,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })
        self._work["last_observation"] = facts or str(output)[:500]

    def all_observations(self) -> list[dict]:
        return self._stm["observations"]

    def facts_summary(self) -> str:
        """Compact summary of all gathered facts — injected into reflector prompt."""
        parts = []
        for obs in self._stm["observations"]:
            if obs["error"]:
                parts.append(f"[{obs['task_id']}] ERROR: {obs['error']}")
            else:
                parts.append(f"[{obs['task_id']}] {obs['facts'] or obs['output'][:300]}")
        return "\n".join(parts) or "(no observations yet)"

    # ── Reflections ───────────────────────────────────────────────────────────

    def add_reflection(self, verdict: str, reasoning: str) -> None:
        """verdict: SATISFIED | PARTIAL | FAILED"""
        self._stm["reflections"].append({
            "iteration": self.iteration,
            "verdict":   verdict,
            "reasoning": reasoning,
        })

    def last_verdict(self) -> str:
        if self._stm["reflections"]:
            return self._stm["reflections"][-1]["verdict"]
        return "PARTIAL"

    # ── Working memory ────────────────────────────────────────────────────────

    def set_working(self, task_id: str = None, reasoning: str = "") -> None:
        self._work["current_task"]    = task_id
        self._work["reasoning_notes"] = reasoning

    def get_context(self) -> str:
        """Full context string to inject into planner/reflector LLM prompts."""
        tasks_str = "\n".join(
            f"  [{t['status'].upper()}] {t['id']}: {t['description']}"
            for t in self._stm["tasks"]
        ) or "  (no tasks yet)"

        return (
            f"GOAL: {self.goal}\n"
            f"ITERATION: {self.iteration}\n\n"
            f"TASK PLAN:\n{tasks_str}\n\n"
            f"GATHERED FACTS:\n{self.facts_summary()}\n\n"
            f"WORKING NOTES: {self._work['reasoning_notes'] or '(none)'}"
        )

    # ── Long-Term Memory ──────────────────────────────────────────────────────

    def save_snapshot(self, endpoint: str, data: Any) -> None:
        """Save an API response snapshot for future change detection."""
        self._ltm["snapshots"][endpoint] = {
            "data":         data,
            "hash":         _hash(data),
            "saved_at":     datetime.now(timezone.utc).isoformat(),
        }
        _save_ltm(self._ltm)

    def diff_snapshot(self, endpoint: str, current_data: Any) -> dict:
        """
        Compare current API response against saved snapshot.
        Returns: {changed: bool, added: list, removed: list, modified: list}
        """
        snap = self._ltm["snapshots"].get(endpoint)
        if not snap:
            return {"changed": False, "reason": "no previous snapshot"}

        current_hash = _hash(current_data)
        if current_hash == snap["hash"]:
            return {"changed": False, "reason": "data identical to snapshot"}

        # Try list-level diff
        old = snap["data"]
        result: dict = {
            "changed":      True,
            "snapshot_age": snap["saved_at"],
            "added":        [],
            "removed":      [],
            "modified":     [],
        }

        if isinstance(current_data, list) and isinstance(old, list):
            old_ids  = {str(i.get("titleId") or i.get("eventId") or i) for i in old  if isinstance(i, dict)}
            new_ids  = {str(i.get("titleId") or i.get("eventId") or i) for i in current_data if isinstance(i, dict)}
            result["added"]   = list(new_ids - old_ids)
            result["removed"] = list(old_ids - new_ids)

        return result

    def get_past_goals(self) -> list[dict]:
        return self._ltm.get("past_goals", [])

    def save_pattern(self, pattern: str) -> None:
        self._ltm["known_patterns"].append({
            "pattern":    pattern,
            "first_seen": datetime.now(timezone.utc).isoformat(),
        })
        _save_ltm(self._ltm)

    # ── Finalize ──────────────────────────────────────────────────────────────

    def finalize(self, outcome: str) -> None:
        """Persist goal outcome to LTM."""
        self._ltm["past_goals"].append({
            "goal":       self.goal,
            "outcome":    outcome,
            "iterations": self.iteration,
            "timestamp":  datetime.now(timezone.utc).isoformat(),
        })
        # Keep only last 50 goals
        self._ltm["past_goals"] = self._ltm["past_goals"][-50:]
        _save_ltm(self._ltm)

    def reasoning_trace(self) -> str:
        """Full reasoning trace for display in UI."""
        lines = [f"GOAL: {self.goal}", f"TOTAL ITERATIONS: {self.iteration}", ""]

        lines.append("── TASK PLAN ──")
        for t in self._stm["tasks"]:
            lines.append(f"  [{t['status'].upper()}] {t['id']}: {t['description']}")

        lines.append("\n── OBSERVATIONS ──")
        for obs in self._stm["observations"]:
            if obs["error"]:
                lines.append(f"  {obs['task_id']} | ERROR: {obs['error']}")
            else:
                lines.append(f"  {obs['task_id']} | {obs['tool']} → {obs['facts'][:200] if obs['facts'] else '(see output)'}")

        lines.append("\n── REFLECTIONS ──")
        for ref in self._stm["reflections"]:
            lines.append(f"  Iter {ref['iteration']}: {ref['verdict']} — {ref['reasoning'][:200]}")

        return "\n".join(lines)
