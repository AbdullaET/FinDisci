"""The MCP server, called the way an MCP client would, but in-process."""

import asyncio
import json

from mcp import Client

from findisci.mcp_server import build_server


def _call(app, name, arguments=None):
    async def go():
        async with Client(build_server(app)) as client:
            return await client.call_tool(name, arguments or {})
    return asyncio.run(go())


def test_lists_read_only_tools_and_the_review_prompt(app):
    async def go():
        async with Client(build_server(app)) as client:
            return await client.list_tools(), await client.list_prompts()
    tools, prompts = asyncio.run(go())
    names = {t.name for t in tools.tools}
    assert names == {"get_spending_summary", "get_transactions", "get_rule_status",
                     "list_categories", "list_goals", "get_cooling_off_list"}
    assert all(t.annotations.read_only_hint for t in tools.tools)
    assert [p.name for p in prompts.prompts] == ["weekly_review"]


def test_tools_return_the_same_figures_as_the_agent(app, eating_out_rule):
    result = _call(app, "get_rule_status", {"month": "2026-11", "as_of": "2026-11-22"})
    assert not result.is_error
    rule = json.loads(result.content[0].text)["rules"][0]
    assert rule["spent"] == "3232.00" and rule["status"] == "close"

    result = _call(app, "get_transactions",
                   {"start_date": "2026-11-16", "end_date": "2026-11-22", "category": "Eating out"})
    payload = json.loads(result.content[0].text)
    assert [t["amount"] for t in payload["transactions"]] == ["467.00", "520.00"]


def test_bad_input_shows_the_reason(imported):
    result = _call(imported, "get_rule_status", {"month": "November"})
    assert result.is_error
    assert "YYYY-MM" in result.content[0].text
