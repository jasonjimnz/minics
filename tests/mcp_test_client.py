"""Minimal committed MCP test client (uses the optional ``mcp`` SDK).

Provides stdio / streamable-http / sse session helpers that run the real
``minics --home <home> mcp`` server and execute an async callback with an
initialized ``ClientSession``.
"""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

T = TypeVar("T")


def clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for MCP server subprocesses: no inherited PYTHONPATH/LLM/OTel."""
    env = {
        key: value
        for key, value in os.environ.items()
        if key != "PYTHONPATH"
        and not key.startswith(
            (
                "LLM_",
                "PROXY_",
                "MINICS_",
                "OTEL_",
                "PHOENIX_",
                "HERMES_",
                "CODEX_",
                "OPENCLAW_",
            )
        )
    }
    if extra:
        env.update(extra)
    return env


async def _with_session(session_factory, calls: Callable[[Any], Awaitable[T]]) -> T:
    async with session_factory() as (read, write):
        from mcp import ClientSession

        async with ClientSession(read, write) as session:
            await session.initialize()
            return await calls(session)


def stdio_session(
    home: str | os.PathLike[str],
    calls: Callable[[Any], Awaitable[T]],
    *,
    env: dict[str, str] | None = None,
    extra_args: list[str] | None = None,
) -> T:
    """Run ``minics --home <home> mcp`` over stdio and execute ``calls``."""
    from mcp.client.stdio import StdioServerParameters, stdio_client

    args = ["-m", "minics", "--home", str(home), "mcp"]
    if extra_args:
        args.extend(extra_args)
    merged = clean_env({"HOME": str(home)})
    if env:
        merged.update(env)
    params = StdioServerParameters(command=sys.executable, args=args, env=merged)

    def factory():
        return stdio_client(params)

    return asyncio.run(_with_session(factory, calls))


def http_session(url: str, calls: Callable[[Any], Awaitable[T]]) -> T:
    """Connect to a streamable-HTTP MCP endpoint and execute ``calls``."""
    from mcp.client.streamable_http import streamable_http_client

    def factory():
        return streamable_http_client(url)

    return asyncio.run(_with_session(factory, calls))


def sse_session(url: str, calls: Callable[[Any], Awaitable[T]]) -> T:
    """Connect to an SSE MCP endpoint and execute ``calls``."""
    from mcp.client.sse import sse_client

    def factory():
        return sse_client(url)

    return asyncio.run(_with_session(factory, calls))


def parse_tool_result(result: Any) -> Any:
    """Decode the JSON payload returned by MiniCS MCP tools."""
    import json

    structured = getattr(result, "structuredContent", None)
    content = getattr(result, "content", None) or []
    text = ""
    for item in content:
        value = getattr(item, "text", None)
        if value is None and isinstance(item, dict):
            value = item.get("text")
        if value:
            text = str(value)
            break
    if not text and isinstance(structured, dict):
        return structured
    return json.loads(text)
