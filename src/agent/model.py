"""
Model factory: returns an OpenAIChatCompletionsModel configured for
either Groq or Ollama based on LLM_PROVIDER in .env.

Both providers expose an OpenAI-compatible /v1 endpoint, so we use
the standard AsyncOpenAI client pointed at the right base_url.

Test this file independently:
    python -m src.agent.model
"""
import os
from dotenv import load_dotenv
from openai import AsyncOpenAI
from agents import OpenAIChatCompletionsModel

load_dotenv(override=True)


def get_model(model_name: str = None) -> OpenAIChatCompletionsModel:
    provider = os.getenv("LLM_PROVIDER", "groq").lower()

    if provider == "groq":
        api_key = os.getenv("GROQ_API_KEY")
        model_name = model_name or os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
        if not api_key:
            raise ValueError("GROQ_API_KEY is not set in .env")
        client = AsyncOpenAI(
            base_url="https://api.groq.com/openai/v1",
            api_key=api_key,
        )

    elif provider == "ollama":
        model_name = model_name or os.getenv("OLLAMA_MODEL", "qwen2.5:7b")
        client = AsyncOpenAI(
            base_url="http://localhost:11434/v1",
            api_key="ollama",
        )

    else:
        raise ValueError(f"Unknown LLM_PROVIDER '{provider}'. Use 'groq' or 'ollama'.")

    return OpenAIChatCompletionsModel(model=model_name, openai_client=client)


if __name__ == "__main__":
    import asyncio
    from agents import Agent, Runner

    async def test():
        model = get_model()
        provider = os.getenv("LLM_PROVIDER", "groq")
        print(f"Provider : {provider}")
        print(f"Model    : {model.model}")

        agent = Agent(
            name="TestAgent",
            instructions="You are a helpful assistant. Answer briefly.",
            model=model,
        )
        result = await Runner.run(agent, input="Say hello in one sentence.")
        print(f"Response : {result.final_output}")

    asyncio.run(test())
