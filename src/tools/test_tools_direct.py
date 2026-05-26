"""
Direct unit tests for all 5 tools — no LLM involved.
Verifies the tool logic works correctly as pure Python functions.

Run:
    python -m src.tools.test_tools_direct
"""
import asyncio
import sys


async def test_sql():
    print("\n--- SQL Tool ---")
    from sqlalchemy import create_engine, text
    from src.tools.sql_tool import run_sql_query, _DB_URL

    engine = create_engine(_DB_URL)
    with engine.connect() as conn:
        conn.execute(text("CREATE TABLE IF NOT EXISTS test_items (id INTEGER PRIMARY KEY, name TEXT)"))
        conn.execute(text("INSERT OR IGNORE INTO test_items VALUES (1, 'Widget'), (2, 'Gadget')"))
        conn.commit()

    result = await run_sql_query.on_invoke_tool(None, '{"query": "SELECT * FROM test_items"}')
    print(f"SQL result: {result}")
    assert "Widget" in result, "SQL tool failed"
    print("PASS")


async def test_file():
    print("\n--- File Tool ---")
    from src.tools.file_tool import read_file, write_file, list_directory

    write_result = await write_file.on_invoke_tool(None, '{"path": "test_output.txt", "content": "Hello from file tool!"}')
    print(f"Write: {write_result}")
    assert "successfully" in write_result

    read_result = await read_file.on_invoke_tool(None, '{"path": "test_output.txt"}')
    print(f"Read: {read_result}")
    assert read_result == "Hello from file tool!"

    list_result = await list_directory.on_invoke_tool(None, '{}')
    print(f"List: {list_result}")
    assert "test_output.txt" in list_result
    print("PASS")


async def test_rest():
    print("\n--- REST Tool ---")
    from src.tools.rest_tool import call_rest_api
    import json

    result = await call_rest_api.on_invoke_tool(
        None,
        '{"method": "GET", "url": "https://httpbin.org/get", "headers": "{}", "body": "{}"}'
    )
    data = json.loads(result)
    print(f"Status: {data['status_code']}")
    assert data["status_code"] == 200
    print("PASS")


async def test_shell():
    print("\n--- Shell Tool ---")
    from src.tools.shell_tool import run_shell_command

    result = await run_shell_command.on_invoke_tool(None, '{"command": "echo Shell tool works!"}')
    print(f"Shell output: {result}")
    assert "Shell tool works" in result or "shell tool works" in result.lower()

    blocked = await run_shell_command.on_invoke_tool(None, '{"command": "rm -rf /"}')
    print(f"Blocked: {blocked}")
    assert "Security Error" in blocked or "Blocked" in blocked
    print("PASS")


async def test_codegen():
    print("\n--- CodeGen Tool (LLM call) ---")
    from src.tools.codegen_tool import generate_code

    result = await generate_code.on_invoke_tool(
        None,
        '{"task": "a function that adds two numbers", "language": "python"}'
    )
    print(f"Generated:\n{result}")
    assert "def " in result or "function" in result.lower()
    print("PASS")


async def main():
    passed = 0
    failed = 0
    tests = [test_sql, test_file, test_shell, test_rest, test_codegen]

    for test_fn in tests:
        try:
            await test_fn()
            passed += 1
        except Exception as e:
            print(f"FAIL: {e}")
            failed += 1

    print(f"\n{'='*40}")
    print(f"Results: {passed} passed, {failed} failed")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
