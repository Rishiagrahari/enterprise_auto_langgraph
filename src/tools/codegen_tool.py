"""
Code Generator Tool: generates code using a specialized sub-agent.

Uses a focused sub-agent with strict coding instructions so the main agent
delegates code writing cleanly.

Test independently:
    python -m src.tools.codegen_tool
"""
from agents import Agent, Runner, function_tool
from src.agent.model import get_model

_CODEGEN_INSTRUCTIONS = """
You are an expert code generator. When given a task:
1. Output ONLY the code block — no explanations, no markdown prose.
2. Wrap the code in a single ```language ... ``` block.
3. Include necessary imports.
4. Write clean, production-ready code with brief inline comments only where non-obvious.
"""


@function_tool
async def generate_code(task: str, language: str = "python") -> str:
    """
    Generate code for a given task using an AI code-generation sub-agent.

    Args:
        task:     Description of what the code should do.
        language: Programming language (default: python). E.g. python, javascript, sql, bash.

    Returns:
        A code block string wrapped in triple backticks.
    """
    codegen_agent = Agent(
        name="CodeGenAgent",
        instructions=_CODEGEN_INSTRUCTIONS,
        model=get_model(),
    )
    prompt = f"Language: {language}\nTask: {task}"
    result = await Runner.run(codegen_agent, input=prompt)
    return result.final_output


if __name__ == "__main__":
    import asyncio
    from agents import Agent, Runner

    async def test():
        agent = Agent(
            name="CodeGenTestAgent",
            instructions="Use the generate_code tool to write code when asked.",
            model=get_model(),
            tools=[generate_code],
        )
        result = await Runner.run(
            agent,
            input="Generate a Python function that reads a CSV file and returns the row count."
        )
        print(result.final_output)

    asyncio.run(test())
