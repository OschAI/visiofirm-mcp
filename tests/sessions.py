"""A session with this server over stdio, through the official MCP SDK's client."""

from __future__ import annotations

import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def stdio_params(vf: dict, **env: str) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "visiofirm_mcp"],
        env={**os.environ, "VISIOFIRM_URL": vf["url"], "VISIOFIRM_API_KEY": vf["key"], **env},
    )


async def with_stdio(vf: dict, body, **env: str):
    async with stdio_client(stdio_params(vf, **env)) as (read, write), ClientSession(read, write) as session:
        init = await session.initialize()
        return await body(session, init)
