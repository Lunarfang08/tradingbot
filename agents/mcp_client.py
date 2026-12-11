"""Minimal synchronous MCP client: launch a stdio MCP server, call one tool, return its text.

Any MCP server can be added in config (command + args); the bot treats everything it returns as untrusted DATA.
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]
BUILTIN = {"market_intel": {"command": sys.executable, "args": [str(ROOT / "mcp_servers" / "market_intel.py")]}}


class McpToolbox:
    def __init__(self, servers: dict[str, dict] | None = None, timeout: float = 25.0):
        self.servers = {**BUILTIN, **(servers or {})}
        self.timeout = timeout

    async def _call(self, server: str, tool: str, args: dict[str, Any]) -> str:
        from mcp import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client

        spec = self.servers[server]
        params = StdioServerParameters(command=spec["command"], args=list(spec.get("args", [])),
                                       env={**os.environ, **(spec.get("env") or {})})
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                res = await session.call_tool(tool, args)
                if getattr(res, "isError", False):
                    raise RuntimeError(f"{server}.{tool} returned an error")
                return "\n".join(getattr(c, "text", "") for c in res.content if getattr(c, "text", ""))

    def call(self, server: str, tool: str, args: dict[str, Any] | None = None) -> str:
        if server not in self.servers:
            raise KeyError(f"unknown MCP server {server!r}")
        return asyncio.run(asyncio.wait_for(self._call(server, tool, args or {}), timeout=self.timeout))
