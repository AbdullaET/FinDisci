"""Talk to the FinDisci MCP server the way Claude Desktop or Claude Code would.

Starts ``python -m findisci.mcp_server`` as a subprocess, does the MCP handshake
over its stdin/stdout, lists the tools and calls two of them. No AI model is
involved: this shows the protocol on its own.

    python scripts/try_mcp.py            # uses the current month
    python scripts/try_mcp.py 2026-11    # or a month you have data for
"""

import asyncio
import json
import os
import sys
from datetime import date
from pathlib import Path

from mcp import Client, StdioServerParameters

REPO = Path(__file__).resolve().parent.parent


async def main(month: str):
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "findisci.mcp_server"],
        cwd=str(REPO),
        env={**os.environ, "PYTHONPATH": str(REPO)},
    )
    async with Client(server) as client:
        tools = await client.list_tools()
        print("Tools the server offers:")
        for tool in tools.tools:
            print(f"  {tool.name}: {tool.description}")

        print(f"\nget_rule_status(month={month}):")
        result = await client.call_tool("get_rule_status", {"month": month})
        print(json.dumps(json.loads(result.content[0].text), indent=2, ensure_ascii=False))

        print("\nAsking for a month that isn't a month shows how errors come back:")
        result = await client.call_tool("get_rule_status", {"month": "soon"})
        print(f"  is_error={result.is_error}: {result.content[0].text}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else date.today().strftime("%Y-%m")))
