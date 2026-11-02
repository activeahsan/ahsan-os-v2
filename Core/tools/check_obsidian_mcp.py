"""Check the local ChatGPT/Codex Obsidian MCP connection without printing notes."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


CORE = Path(__file__).resolve().parents[1]


async def main() -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(CORE / "integrations/chatgpt/obsidian_mcp.py")],
        cwd=CORE,
    )
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            listed = await session.list_tools()
            names = sorted(tool.name for tool in listed.tools)
            expected = {
                "search_obsidian",
                "read_obsidian_note",
                "save_to_obsidian",
                "get_ahsan_os_status",
            }
            if set(names) != expected:
                raise RuntimeError(f"Unexpected MCP tools: {names}")
            status = await session.call_tool("get_ahsan_os_status", {})
            if status.isError:
                raise RuntimeError("MCP status tool failed")
            search = await session.call_tool("search_obsidian", {"query": "unlikely_mcp_probe_9348"})
            if search.isError:
                raise RuntimeError("MCP search tool failed")
            print(json.dumps({"initialized": True, "tools": names, "status_ok": True, "search_ok": True}))


if __name__ == "__main__":
    asyncio.run(main())
