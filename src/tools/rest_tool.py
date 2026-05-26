"""
REST Tool: makes HTTP requests using httpx.

Supports GET, POST, PUT, PATCH, DELETE.
Headers and body are passed as JSON strings.

Test independently:
    python -m src.tools.rest_tool
"""
import json
import httpx
from agents import function_tool


@function_tool
async def call_rest_api(method: str, url: str, headers: str = "{}", body: str = "{}") -> str:
    """
    Make an HTTP request to a REST API endpoint.

    Args:
        method:  HTTP method — GET, POST, PUT, PATCH, DELETE.
        url:     Full URL including query params if needed.
        headers: JSON string of request headers, e.g. '{"Authorization": "Bearer token"}'.
        body:    JSON string of request body (ignored for GET/DELETE).

    Returns:
        JSON string with keys: status_code, headers, body.
    """
    allowed_methods = {"GET", "POST", "PUT", "PATCH", "DELETE"}
    method = method.upper()
    if method not in allowed_methods:
        return f"Error: method must be one of {allowed_methods}"

    try:
        parsed_headers = json.loads(headers) if headers else {}
        parsed_body = json.loads(body) if body and method not in ("GET", "DELETE") else None
    except json.JSONDecodeError as e:
        return f"Error parsing headers/body JSON: {e}"

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.request(
                method=method,
                url=url,
                headers=parsed_headers,
                json=parsed_body,
            )
            try:
                resp_body = response.json()
            except Exception:
                resp_body = response.text

            return json.dumps({
                "status_code": response.status_code,
                "headers": dict(response.headers),
                "body": resp_body,
            }, default=str)
    except Exception as e:
        return f"HTTP Error: {e}"


if __name__ == "__main__":
    import asyncio
    from agents import Agent, Runner
    from src.agent.model import get_model

    async def test():
        agent = Agent(
            name="RESTTestAgent",
            instructions="Use the call_rest_api tool to fetch data from APIs.",
            model=get_model(),
            tools=[call_rest_api],
        )
        result = await Runner.run(
            agent,
            input="Fetch a random joke from https://official-joke-api.appspot.com/random_joke using a GET request."
        )
        print(result.final_output)

    asyncio.run(test())
