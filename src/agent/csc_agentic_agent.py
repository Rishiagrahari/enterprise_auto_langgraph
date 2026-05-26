"""
Agentic WB CSC Calendar Agent

Transforms high-level goals into multi-step autonomous execution.

Architecture:
  Planner   → breaks goal into tasks
  Executor  → calls tools (API + domain analysis)
  Observer  → extracts facts from tool output
  Reflector → decides: done / next step / failed
  Memory    → persists context within and across sessions

Supported goals:
  "Detect date conflicts in the next 30 days"
  "Prioritize upcoming events by urgency"
  "Identify new calendar updates since last week"
  "Generate a preparation roadmap for Q2"
  "Analyze release trends by distributor"

Run standalone:
  uv run src/agent/csc_agentic_agent.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv(override=True)

# Make sibling modules importable
_here = Path(__file__).resolve().parent
sys.path.insert(0, str(_here))

from agents import Agent, Runner                          # noqa: E402
from model import get_model                               # noqa: E402
from csc_memory import AgentMemory                        # noqa: E402
import csc_domain_tools as domain                        # noqa: E402

# Reuse the existing API call infrastructure from wb_csc_agent
from wb_csc_agent import call_csc_api, create_csc_agent  # noqa: E402

MAX_ITERATIONS = 10   # hard cap on the plan→act→reflect loop


# ── LLM setup ────────────────────────────────────────────────────────────────

_model = get_model(os.getenv("CSC_MODEL"))


# ── Planner agent ─────────────────────────────────────────────────────────────

_PLANNER_PROMPT = """You are a planning agent for the WB CSC Calendar system.

Given a user goal and current context, produce a JSON task list.
Each task must be a concrete, atomic step that can be executed by one tool.

Available tools:
  - call_api: fetch data from the CSC API (calendar-view, title-view, event-data, search, filter, user/profile)
  - detect_conflicts: analyse fetched title list for overlapping release dates
  - prioritize: rank upcoming titles by urgency and box office
  - detect_changes: diff current data vs. saved snapshot (for "what changed" goals)
  - analyze_trends: find patterns across all titles (genre, distributor, windows)
  - generate_roadmap: build week-by-week preparation timeline

Output ONLY valid JSON in this exact format:
{
  "tasks": [
    {"id": "T1", "description": "Fetch all upcoming titles from /title-view", "tool_hint": "call_api"},
    {"id": "T2", "description": "Run conflict detection on fetched titles", "tool_hint": "detect_conflicts", "depends_on": "T1"}
  ]
}

Rules:
- Always start with a call_api task to fetch the data you need
- Maximum 5 tasks per plan
- Be specific: include the API path in call_api task descriptions
- Do not include tasks that are already marked DONE in the context
"""


async def _plan(goal: str, memory: AgentMemory) -> list[dict]:
    """Call the planner LLM. Returns list of task dicts."""
    planner = Agent(
        name="CSC_Planner",
        instructions=_PLANNER_PROMPT,
        model=_model,
    )
    prompt = (
        f"USER GOAL: {goal}\n\n"
        f"CURRENT CONTEXT:\n{memory.get_context()}\n\n"
        "Produce the task list JSON:"
    )
    result = await Runner.run(planner, input=prompt, max_turns=3)
    raw = result.final_output or ""

    # Extract JSON block
    try:
        start = raw.index("{")
        end   = raw.rindex("}") + 1
        data  = json.loads(raw[start:end])
        return data.get("tasks", [])
    except Exception:
        # Fallback: single generic task
        return [{"id": "T1", "description": goal, "tool_hint": "call_api"}]


# ── Reflector agent ───────────────────────────────────────────────────────────

_REFLECTOR_PROMPT = """You are a reflection agent for the WB CSC Calendar system.

Given the original goal and all gathered facts so far, decide:
  SATISFIED  — the goal has been fully answered
  PARTIAL    — more steps are needed (explain what is missing)
  FAILED     — the goal cannot be completed (explain why)

Output ONLY valid JSON:
{"verdict": "SATISFIED", "reasoning": "All conflicts identified and ranked."}
{"verdict": "PARTIAL",   "reasoning": "Have title data but haven't run conflict detection yet."}
{"verdict": "FAILED",    "reasoning": "API returned 401 and re-auth is needed."}
"""


async def _reflect(goal: str, memory: AgentMemory) -> tuple[str, str]:
    """Call the reflector LLM. Returns (verdict, reasoning)."""
    reflector = Agent(
        name="CSC_Reflector",
        instructions=_REFLECTOR_PROMPT,
        model=_model,
    )
    prompt = (
        f"ORIGINAL GOAL: {goal}\n\n"
        f"GATHERED FACTS:\n{memory.facts_summary()}\n\n"
        f"TASK STATUS:\n"
        + "\n".join(f"  [{t['status'].upper()}] {t['id']}: {t['description']}"
                    for t in memory.all_tasks())
        + "\n\nVerdict JSON:"
    )
    result = await Runner.run(reflector, input=prompt, max_turns=3)
    raw = result.final_output or ""

    try:
        start = raw.index("{")
        end   = raw.rindex("}") + 1
        data  = json.loads(raw[start:end])
        return data.get("verdict", "PARTIAL"), data.get("reasoning", "")
    except Exception:
        return "PARTIAL", "Could not parse reflector output"


# ── Tool executor ─────────────────────────────────────────────────────────────

def _extract_titles(api_output: str) -> list[dict]:
    """Pull the titles/results list out of an API response string."""
    try:
        # Response format: "HTTP 200\n\n{...}"
        body = api_output.split("\n\n", 1)[-1]
        data = json.loads(body)
        if isinstance(data, list):
            return data
        for key in ("titles", "results", "events", "data"):
            if key in data and isinstance(data[key], list):
                return data[key]
    except Exception:
        pass
    return []


async def _execute_task(task: dict, memory: AgentMemory, fetched_titles: list[dict]) -> tuple[str, str, list[dict]]:
    """
    Run the right tool for a task.
    Returns (raw_output, extracted_facts, updated_fetched_titles).
    """
    hint        = task.get("tool_hint", "call_api")
    description = task["description"]
    task_id     = task["id"]

    # ── API call tasks ────────────────────────────────────────────────────────
    if hint == "call_api":
        # Use the existing csc_agent to handle the API call naturally
        csc_agent = create_csc_agent()
        try:
            result = await Runner.run(csc_agent, input=description, max_turns=5)
            raw = result.final_output or "(no output)"
        except Exception as e:
            raw = f"ERROR: {e}"

        titles = _extract_titles(raw)
        if titles:
            fetched_titles = titles
            # Save snapshot for future change detection
            memory.save_snapshot("title-view", titles)

        facts = (
            f"Fetched {len(titles)} titles from API." if titles
            else f"API response: {raw[:300]}"
        )
        return raw, facts, fetched_titles

    # ── Domain analysis tasks ─────────────────────────────────────────────────
    if not fetched_titles:
        return "(no data)", "No API data available — run a call_api task first", fetched_titles

    if hint == "detect_conflicts":
        result = domain.detect_date_conflicts(fetched_titles)
        facts  = (
            f"Found {result['total_conflicts']} date conflicts. "
            + (f"Top: {result['conflicts'][0]['title_a']} vs {result['conflicts'][0]['title_b']} "
               f"({result['conflicts'][0]['severity']} severity, {result['conflicts'][0]['days_apart']} days apart)"
               if result["conflicts"] else "No conflicts.")
        )
        return json.dumps(result, indent=2), facts, fetched_titles

    if hint == "prioritize":
        result = domain.prioritize_events(fetched_titles, horizon_days=30)
        top3   = result["ranked"][:3]
        facts  = (
            f"{result['total_upcoming']} titles releasing in next 30 days. "
            + "Top 3: " + ", ".join(f"{r['title']} ({r['priority']}, {r['days_until']}d)" for r in top3)
            if top3 else f"{result['total_upcoming']} upcoming titles found."
        )
        return json.dumps(result, indent=2), facts, fetched_titles

    if hint == "detect_changes":
        ltm = memory._ltm
        snap = ltm.get("snapshots", {}).get("title-view", {}).get("data")
        result = domain.detect_changes(fetched_titles, snap)
        facts  = result.get("summary", "Change detection complete")
        return json.dumps(result, indent=2), facts, fetched_titles

    if hint == "analyze_trends":
        result = domain.analyze_trends(fetched_titles)
        facts  = "Trends: " + " | ".join(result.get("insights", ["No insights"]))
        return json.dumps(result, indent=2), facts, fetched_titles

    if hint == "generate_roadmap":
        result = domain.generate_roadmap(fetched_titles, horizon_days=60)
        facts  = f"Roadmap: {result['total_weeks']} weeks planned over {result['horizon_days']} days."
        return json.dumps(result, indent=2), facts, fetched_titles

    # Unknown hint — treat as API call
    return "(unsupported tool)", f"Unknown tool hint: {hint}", fetched_titles


# ── Final answer generator ────────────────────────────────────────────────────

async def _generate_answer(goal: str, memory: AgentMemory) -> str:
    """Ask the LLM to compose a final human-readable answer from all gathered facts."""
    answer_agent = Agent(
        name="CSC_AnswerAgent",
        instructions=(
            "You are a WB CSC Calendar analyst. "
            "Given a goal and gathered facts, produce a clear, concise, actionable answer. "
            "Use bullet points or numbered lists where appropriate. "
            "Do NOT mention tools, API calls, or internal steps — just present the findings."
        ),
        model=_model,
    )
    prompt = (
        f"GOAL: {goal}\n\n"
        f"GATHERED FACTS:\n{memory.facts_summary()}\n\n"
        "Provide the final answer:"
    )
    result = await Runner.run(answer_agent, input=prompt, max_turns=3)
    return result.final_output or "(no answer generated)"


# ── Main agentic loop ─────────────────────────────────────────────────────────

async def run_goal(goal: str, verbose: bool = True) -> str:
    """
    Execute a high-level goal autonomously.

    Returns:
        Final answer string (includes reasoning trace if verbose=True)
    """
    memory = AgentMemory(goal=goal)
    fetched_titles: list[dict] = []

    if verbose:
        print(f"\n{'='*60}")
        print(f"  GOAL: {goal}")
        print(f"{'='*60}")

    for iteration in range(1, MAX_ITERATIONS + 1):
        memory.iteration = iteration

        if verbose:
            print(f"\n── Iteration {iteration} ──────────────────────────────────")

        # Step 1: Plan (only on first iteration or when tasks are exhausted)
        if not memory.pending_tasks():
            if verbose:
                print("  [PLANNER] Decomposing goal into tasks...")
            tasks = await _plan(goal, memory)
            memory.set_tasks(tasks)
            if verbose:
                for t in tasks:
                    print(f"    {t['id']}: {t['description']}")

        # Step 2: Pick next pending task
        pending = memory.pending_tasks()
        if not pending:
            if verbose:
                print("  [LOOP] No more pending tasks — reflecting...")
        else:
            task = pending[0]
            memory.mark_task(task["id"], "in_progress")
            memory.set_working(task_id=task["id"], reasoning=f"Executing: {task['description']}")

            if verbose:
                print(f"  [EXECUTOR] Running {task['id']}: {task['description']}")

            # Step 3: Execute
            raw_output, facts, fetched_titles = await _execute_task(task, memory, fetched_titles)
            memory.add_observation(
                task_id=task["id"],
                tool=task.get("tool_hint", "call_api"),
                output=raw_output,
                facts=facts,
                error="ERROR" if raw_output.startswith("ERROR") else "",
            )
            memory.mark_task(task["id"], "done")

            if verbose:
                print(f"  [OBSERVER] {facts}")

        # Step 4: Reflect
        if verbose:
            print("  [REFLECTOR] Evaluating goal satisfaction...")
        verdict, reasoning = await _reflect(goal, memory)
        memory.add_reflection(verdict=verdict, reasoning=reasoning)

        if verbose:
            print(f"  [REFLECTOR] {verdict}: {reasoning[:120]}")

        # Step 5: Decide
        if verdict == "SATISFIED":
            if verbose:
                print("\n  ✓ Goal satisfied — generating final answer...")
            break

        if verdict == "FAILED":
            if verbose:
                print("\n  ✗ Goal cannot be completed")
            memory.finalize(outcome=f"FAILED: {reasoning}")
            return f"Could not complete goal: {reasoning}\n\n{memory.reasoning_trace()}"

    # Generate the final human-readable answer
    answer = await _generate_answer(goal, memory)
    memory.finalize(outcome=answer[:200])

    if verbose:
        print(f"\n{'='*60}")
        print("  FINAL ANSWER")
        print(f"{'='*60}")
        print(answer)
        print(f"\n{'─'*60}")
        print(memory.reasoning_trace())

    return answer


def create_agentic_csc_agent():
    """
    Returns a simple wrapper dict used by enterAutoAgent.
    The real work is done by run_goal().
    """
    return {"type": "agentic_csc", "run": run_goal}


# ── Standalone CLI ────────────────────────────────────────────────────────────

if __name__ == "__main__":
    DEMO_GOALS = [
        "Detect date conflicts in upcoming releases",
        "Prioritize upcoming events by urgency for the next 30 days",
        "Analyze release trends by distributor and genre",
        "Generate a preparation roadmap for the next 60 days",
        "Identify new calendar updates since last week",
    ]

    print("\nAgentic CSC Calendar Agent")
    print("━" * 40)
    print("Example goals:")
    for i, g in enumerate(DEMO_GOALS, 1):
        print(f"  {i}. {g}")
    print("\nType your goal or pick a number (1-5). Type 'quit' to exit.\n")

    async def main():
        while True:
            try:
                user = input("Goal: ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not user:
                continue
            if user.lower() in ("quit", "exit", "q"):
                break
            if user.isdigit() and 1 <= int(user) <= len(DEMO_GOALS):
                user = DEMO_GOALS[int(user) - 1]
            await run_goal(user, verbose=True)
            print()

    asyncio.run(main())
