"""
SQL Tool: executes read-only SQL queries via SQLAlchemy.

Supports SQLite (default), PostgreSQL, MySQL — anything SQLAlchemy supports.
DB_URL is read from .env.

Test independently:
    python -m src.tools.sql_tool
"""
import json
import os
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from agents import function_tool

load_dotenv(override=True)

_DB_URL = os.getenv("DB_URL", "sqlite:///./workspace/data.db")


@function_tool
def run_sql_query(query: str) -> str:
    """
    Execute a SQL SELECT query and return results as a JSON string.
    Only SELECT statements are allowed for safety.
    The database is configured via DB_URL in .env.

    Args:
        query: A SQL SELECT query string.

    Returns:
        JSON string of rows, or an error message.
    """
    stripped = query.strip().upper()
    if not stripped.startswith("SELECT"):
        return "Error: Only SELECT queries are allowed."

    try:
        engine = create_engine(_DB_URL)
        with engine.connect() as conn:
            result = conn.execute(text(query))
            rows = [dict(row._mapping) for row in result]
            return json.dumps(rows, default=str)
    except Exception as e:
        return f"SQL Error: {e}"


if __name__ == "__main__":
    import asyncio
    from agents import Agent, Runner
    from src.agent.model import get_model

    # seed a test table in SQLite
    from sqlalchemy import create_engine
    engine = create_engine(_DB_URL)
    with engine.connect() as conn:
        conn.execute(text("CREATE TABLE IF NOT EXISTS employees (id INTEGER PRIMARY KEY, name TEXT, dept TEXT)"))
        conn.execute(text("INSERT OR IGNORE INTO employees VALUES (1,'Alice','Engineering')"))
        conn.execute(text("INSERT OR IGNORE INTO employees VALUES (2,'Bob','Marketing')"))
        conn.commit()

    async def test():
        agent = Agent(
            name="SQLTestAgent",
            instructions="Use the run_sql_query tool to answer questions about the database.",
            model=get_model(),
            tools=[run_sql_query],
        )
        result = await Runner.run(agent, input="List all employees from the employees table.")
        print(result.final_output)

    asyncio.run(test())
