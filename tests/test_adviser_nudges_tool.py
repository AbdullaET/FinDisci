"""The adviser's get_nudges tool: it reads nudges FinDisci already made and changes nothing."""

import json
from datetime import date, datetime

import pytest

from findisci import nudges
from findisci.agent import adviser as adviser_module
from findisci.agent import data
from findisci.agent.adviser import ask
from findisci.agent.tools import run_tool
from findisci.extensions import db
from findisci.models import Nudge
from findisci.owner import acting_as
from tests.conftest import sign_in
from tests.fake_anthropic import FakeClient, response, tool_use

NOV_24 = datetime(2026, 11, 24, 9, 0)   # Eating out is close: ₹3,232 of ₹4,000
NOV_30 = datetime(2026, 11, 30, 20, 0)  # Eating out is over: ₹4,202


@pytest.fixture
def close_then_broken(eating_out_rule):
    """A 'close' nudge on Nov 24, replaced (dismissed) by a 'broken' one on Nov 30."""
    nudges.check(NOV_24)
    nudges.check(NOV_30)
    return eating_out_rule


def test_open_nudges_only_by_default(close_then_broken):
    result = data.list_nudges()
    assert result["returned"] == 1 and result["total_matching"] == 1 and not result["truncated"]
    nudge = result["nudges"][0]
    assert nudge["kind"] == "rule_broken" and nudge["dismissed"] is False
    assert nudge["said_on"] == "2026-11-30"
    assert "over by ₹202.00" in nudge["message"]
    assert "get_rule_status" in result["note"]


def test_dismissed_nudges_come_after_open_ones(close_then_broken):
    result = data.list_nudges(include_dismissed=True)
    assert [(n["kind"], n["dismissed"]) for n in result["nudges"]] == [
        ("rule_broken", False), ("rule_close", True)]


def test_limit_and_bad_input(close_then_broken):
    result = data.list_nudges(include_dismissed=True, limit=1)
    assert result["returned"] == 1 and result["total_matching"] == 2 and result["truncated"]
    for bad in (0, 51, "5", True):
        with pytest.raises(data.ToolInputError, match="1 to 50"):
            data.list_nudges(limit=bad)
    with pytest.raises(data.ToolInputError, match="include_dismissed"):
        data.list_nudges(include_dismissed="yes")


def test_reading_nudges_changes_nothing(eating_out_rule):
    # Nov 24 has a nudge worth saying, but reading must not make one: only the
    # scheduler's nudge check saves nudges.
    before = Nudge.query.count()
    assert data.list_nudges()["nudges"] == []
    run_tool("get_nudges", {"include_dismissed": None, "limit": None})
    assert Nudge.query.count() == before == 0
    assert not db.session.new and not db.session.dirty


def test_runs_through_the_dispatcher(close_then_broken):
    text, is_error = run_tool("get_nudges", {"include_dismissed": True, "limit": 5})
    assert not is_error and json.loads(text)["returned"] == 2
    text, is_error = run_tool("get_nudges", {"include_dismissed": None, "limit": 500})
    assert is_error and "1 to 50" in text


def test_the_adviser_can_plan_with_it(close_then_broken):
    plan = {"goal": "Say what needs attention this month.",
            "steps": [{"step": "See what FinDisci has flagged", "tools": ["get_nudges"]},
                      {"step": "Get current rule figures", "tools": ["get_rule_status"]}]}
    done = {"steps": [{"step": s["step"], "status": "done"} for s in plan["steps"]],
            "reason": "Both results are in."}
    answer = {"answer": "Your eating out rule is over its limit: ₹4,202 spent of ₹4,000.",
              "verdict": "not_yes_no",
              "reasoning": ["FinDisci flagged Eating out on 2026-11-30, over by ₹202.",
                            "get_rule_status confirms ₹4,202 spent of ₹4,000."],
              "caveats": [], "follow_ups": []}
    client = FakeClient([
        response(tool_use("p1", "make_plan", plan)),
        response(tool_use("d1", "get_nudges", {"include_dismissed": None, "limit": None}),
                 tool_use("d2", "get_rule_status", {"month": "2026-11", "as_of": None})),
        response(tool_use("u1", "update_plan", done), tool_use("s1", "submit_answer", answer)),
    ])
    result = ask("What should I pay attention to?", client=client, model="test-model",
                 as_of=date(2026, 11, 30))

    assert [e["tool"] for e in result.tool_log] == ["make_plan", "get_nudges", "get_rule_status",
                                                    "update_plan"]
    assert result.unbacked_amounts == []  # every figure came from a tool result
    # The nudges went back to the model as a tool_result for its get_nudges call.
    results = client.requests[2]["messages"][-1]["content"]
    nudge_result = next(r for r in results if r["tool_use_id"] == "d1")
    assert json.loads(nudge_result["content"])["nudges"][0]["kind"] == "rule_broken"


def test_only_the_signed_in_users_nudges(close_then_broken, users):
    """Nudge rows belong to a user (findisci/owner.py), so each person's adviser sees only theirs."""
    with acting_as(users["editor"]):
        db.session.add(Nudge(created_at=NOV_30, kind="cooling_off_ready", priority=30,
                             dedupe_key="purchase:1:ready", message="Editor's headphones are ready.",
                             endpoint="cooling_off.index", endpoint_args={}))
        db.session.commit()
        mine = data.list_nudges(include_dismissed=True)
        assert [n["message"] for n in mine["nudges"]] == ["Editor's headphones are ready."]
        assert mine["total_matching"] == 1

        text, is_error = run_tool("get_nudges", {"include_dismissed": True, "limit": None})
        assert not is_error and "Eating out" not in text

    with acting_as(users["viewer"]):
        assert data.list_nudges(include_dismissed=True)["nudges"] == []

    # The admin's own two nudges (made by the fixture), and not the editor's.
    theirs = data.list_nudges(include_dismissed=True)
    assert [n["kind"] for n in theirs["nudges"]] == ["rule_broken", "rule_close"]


def test_the_adviser_page_reads_only_the_signed_in_users_nudges(app, close_then_broken, users,
                                                                  monkeypatch):
    # The admin has nudges; the editor, signed in on the web, has none.
    plan = {"goal": "See what needs attention.",
            "steps": [{"step": "See what FinDisci has flagged", "tools": ["get_nudges"]}]}
    client = FakeClient([
        response(tool_use("p1", "make_plan", plan)),
        response(tool_use("d1", "get_nudges", {"include_dismissed": True, "limit": None})),
        response(tool_use("u1", "update_plan", {"steps": [{"step": plan["steps"][0]["step"],
                                                           "status": "done"}],
                                                "reason": "Done."}),
                 tool_use("s1", "submit_answer", {"answer": "Nothing needs your attention.",
                                                  "verdict": "not_yes_no",
                                                  "reasoning": ["FinDisci hasn't flagged anything."],
                                                  "caveats": [], "follow_ups": []})),
    ])
    monkeypatch.setattr(adviser_module, "make_client", lambda: client)
    browser = sign_in(app.test_client(), "editor")
    resp = browser.post("/adviser/ask", data={"question": "What should I pay attention to?",
                                              "as_of": "2026-11-30"})
    assert resp.status_code == 302
    results = client.requests[2]["messages"][-1]["content"]
    nudge_result = json.loads(next(r for r in results if r["tool_use_id"] == "d1")["content"])
    assert nudge_result["nudges"] == [] and nudge_result["total_matching"] == 0
