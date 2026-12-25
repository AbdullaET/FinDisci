"""Tool definitions the model sees, and the dispatcher that runs them."""

import json

from findisci.agent.tools import READ_TOOLS, TOOLS, run_tool


def _schemas(schema):
    yield schema
    for prop in schema.get("properties", {}).values():
        if prop.get("type") == "object":
            yield from _schemas(prop)
        if prop.get("type") == "array":
            yield from _schemas(prop["items"])


def test_every_tool_is_a_valid_strict_tool():
    names = [t["name"] for t in TOOLS]
    assert len(names) == len(set(names))
    for tool in TOOLS:
        assert tool["strict"] is True
        assert len(tool["description"]) > 20
        for schema in _schemas(tool["input_schema"]):
            assert schema["additionalProperties"] is False, tool["name"]
            assert sorted(schema["required"]) == sorted(schema["properties"]), tool["name"]


def test_read_tools_return_json(eating_out_rule):
    text, is_error = run_tool("get_rule_status", {"month": "2026-11", "as_of": "2026-11-22"})
    assert not is_error
    assert json.loads(text)["rules"][0]["status"] == "close"

    text, is_error = run_tool("get_transactions", {"start_date": "2026-11-16", "end_date": "2026-11-22",
                                                   "category": None, "limit": None})
    assert not is_error and json.loads(text)["returned"] == 5


def test_every_read_tool_runs(imported):
    sample_input = {
        "get_spending_summary": {"start_date": "2026-11-16", "end_date": "2026-11-22"},
        "get_transactions": {"start_date": "2026-11-16", "end_date": "2026-11-22", "category": None, "limit": 5},
        "get_rule_status": {"month": "2026-11", "as_of": None},
        "list_categories": {},
        "list_goals": {},
        "get_cooling_off_list": {},
    }
    assert set(sample_input) == {t["name"] for t in READ_TOOLS}
    for name, arguments in sample_input.items():
        text, is_error = run_tool(name, arguments)
        assert not is_error, (name, text)
        json.loads(text)


def test_errors_go_back_to_the_model(imported):
    assert run_tool("delete_everything", {}) == ("Unknown tool 'delete_everything'.", True)
    text, is_error = run_tool("get_rule_status", {"month": "Nov"})
    assert is_error and "YYYY-MM" in text
    text, is_error = run_tool("get_spending_summary", {"start_date": "2026-11-16"})
    assert is_error and "end_date" in text
    assert run_tool("list_goals", "not a dict")[1] is True


def test_submit_review_is_not_a_read_tool(imported):
    text, is_error = run_tool("submit_review", {})
    assert is_error
