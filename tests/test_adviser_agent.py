"""The adviser's plan-act-explain loop, run against a scripted fake model."""

import json
from datetime import date

import pytest

from findisci.agent import adviser
from findisci.agent.adviser import (MAX_DATA_CALLS, MAX_TURNS, TOOLS, AdviserError, ask,
                                    default_as_of, save_answer, tool_log_lines)
from findisci.agent.llm import FALLBACK_BETA
from findisci.models import AdviserConversation, AdviserTurn
from tests.fake_anthropic import FakeClient, response, text, tool_use

AS_OF = date(2026, 11, 22)
QUESTION = "Can I afford a ₹1,500 dinner out this month?"

PLAN = {"goal": "Check whether a ₹1,500 dinner fits the eating out rule this month.",
        "steps": [{"step": "See what a ₹1,500 dinner does to the eating out rule", "tools": ["what_if_spend"]},
                  {"step": "Check how November compares with other months", "tools": ["get_monthly_history"]}]}
DONE = {"steps": [{"step": PLAN["steps"][0]["step"], "status": "done"},
                  {"step": PLAN["steps"][1]["step"], "status": "done"}],
        "reason": "Both results are in."}
WHAT_IF = {"amount": "1500", "category": "Eating out", "on_date": "2026-11-22"}
HISTORY = {"end_month": "2026-11", "months": 3, "category": "Eating out"}
ANSWER = {
    "answer": "Not without breaking your eating out rule. A ₹1,500 dinner would take it to ₹4,732, ₹732 over.",
    "verdict": "yes_but",
    "reasoning": ["You've spent ₹3,232 of ₹4,000, so ₹768 is left for 9 days.",
                  "Adding ₹1,500 brings it to ₹4,732, which is ₹732 over the limit."],
    "caveats": ["Cash spent on food isn't in your statement."],
    "follow_ups": ["What if I spend ₹700 instead?", "When does the rule reset?"],
}


def plan_then_answer():
    return [
        response(text("I'll plan first."), tool_use("p1", "make_plan", PLAN)),
        response(tool_use("d1", "what_if_spend", WHAT_IF), tool_use("d2", "get_monthly_history", HISTORY)),
        response(tool_use("u1", "update_plan", DONE), tool_use("s1", "submit_answer", ANSWER)),
    ]


def test_tools_are_valid_strict_tools():
    names = [t["name"] for t in TOOLS]
    assert len(names) == len(set(names))
    assert names[:2] == ["make_plan", "update_plan"] and names[-1] == "submit_answer"

    def objects(schema):
        if schema.get("type") == "object":
            yield schema
            for prop in schema["properties"].values():
                yield from objects(prop)
        elif schema.get("type") == "array":
            yield from objects(schema["items"])

    for tool in TOOLS:
        assert tool["strict"] is True
        for schema in objects(tool["input_schema"]):
            assert schema["additionalProperties"] is False, tool["name"]
            assert sorted(schema["required"]) == sorted(schema["properties"]), tool["name"]


def test_plan_act_explain(eating_out_rule):
    client = FakeClient(plan_then_answer())
    result = ask(QUESTION, client=client, model="test-model", as_of=AS_OF)

    assert result.verdict == "yes_but" and result.answer == ANSWER["answer"]
    assert result.reasoning == ANSWER["reasoning"] and result.caveats == ANSWER["caveats"]
    assert result.goal == PLAN["goal"]
    assert [s["status"] for s in result.plan] == ["done", "done"]
    assert result.plan_versions == 2 and result.rounds == 3
    assert result.unbacked_amounts == []  # ₹1,500 is from the question, the rest from tools
    assert [e["tool"] for e in result.tool_log] == ["make_plan", "what_if_spend",
                                                    "get_monthly_history", "update_plan"]

    first, second, third = client.requests
    assert first["model"] == "test-model"
    assert first["betas"] == [FALLBACK_BETA] and first["fallbacks"] == "default"
    assert first["output_config"] == {"effort": "medium"}
    assert "Today is 2026-11-22 (Sunday)" in first["messages"][0]["content"]
    assert QUESTION in first["messages"][0]["content"]
    # Both parallel calls' results come back together, in order, in one user turn.
    results = third["messages"][-1]["content"]
    assert [r["tool_use_id"] for r in results] == ["d1", "d2"]
    assert json.loads(results[0]["content"])["rules"][0]["over_by_after"] == "732.00"


def test_data_tools_are_refused_before_a_plan(eating_out_rule):
    client = FakeClient([
        response(tool_use("d1", "what_if_spend", WHAT_IF)),
        *plan_then_answer(),
    ])
    result = ask(QUESTION, client=client, model="m", as_of=AS_OF)
    refused = client.requests[1]["messages"][-1]["content"][0]
    assert refused["is_error"] and "make_plan" in refused["content"]
    assert result.tool_log[0] == {"tool": "what_if_spend", "input": WHAT_IF, "error": True, "round": 1}


def test_answer_is_refused_while_steps_are_todo(eating_out_rule):
    client = FakeClient([
        response(tool_use("p1", "make_plan", PLAN)),
        response(tool_use("d1", "what_if_spend", WHAT_IF)),
        response(tool_use("s1", "submit_answer", ANSWER)),
        response(tool_use("u1", "update_plan", {
            "steps": [{"step": PLAN["steps"][0]["step"], "status": "done"},
                      {"step": PLAN["steps"][1]["step"], "status": "skipped"}],
            "reason": "History doesn't change the answer."}),
            tool_use("s2", "submit_answer", ANSWER)),
    ])
    result = ask(QUESTION, client=client, model="m", as_of=AS_OF)
    refused = client.requests[3]["messages"][-1]["content"][0]
    assert refused["is_error"] and "Step 1, 2" in refused["content"]
    assert [s["status"] for s in result.plan] == ["done", "skipped"]


def test_answer_needs_some_data(imported):
    client = FakeClient([
        response(tool_use("p1", "make_plan", PLAN)),
        response(tool_use("u1", "update_plan", {**DONE, "reason": "skip"}), tool_use("s1", "submit_answer", ANSWER)),
        response(tool_use("d1", "what_if_spend", WHAT_IF)),
        response(tool_use("s2", "submit_answer", ANSWER)),
    ])
    ask(QUESTION, client=client, model="m", as_of=AS_OF)
    refused = client.requests[2]["messages"][-1]["content"][1]
    assert refused["is_error"] and "at least one data tool" in refused["content"]


@pytest.mark.parametrize("bad_plan, message", [
    ({"goal": "g", "steps": []}, "at least one step"),
    ({"goal": "g", "steps": [{"step": "x", "tools": ["read_my_mind"]}]}, "Unknown tool 'read_my_mind'"),
    ({"goal": "g", "steps": [{"step": "x", "tools": []}] * 7}, "at most 6"),
    ({"goal": " ", "steps": [{"step": "x", "tools": []}]}, "needs a goal"),
])
def test_bad_plans_go_back_as_errors(imported, bad_plan, message):
    client = FakeClient([response(tool_use("p1", "make_plan", bad_plan)), *plan_then_answer()])
    ask(QUESTION, client=client, model="m", as_of=AS_OF)
    refused = client.requests[1]["messages"][-1]["content"][0]
    assert refused["is_error"] and message in refused["content"]


def test_second_make_plan_is_refused(eating_out_rule):
    client = FakeClient([
        response(tool_use("p1", "make_plan", PLAN), tool_use("p2", "make_plan", PLAN)),
        *plan_then_answer()[1:],
    ])
    ask(QUESTION, client=client, model="m", as_of=AS_OF)
    second = client.requests[1]["messages"][-1]["content"][1]
    assert second["is_error"] and "update_plan" in second["content"]


def test_invented_figures_are_flagged(eating_out_rule):
    invented = {**ANSWER, "reasoning": ANSWER["reasoning"] + ["That's about Rs. 157 a day for the rest of the month."]}
    steps = plan_then_answer()
    steps[2] = response(tool_use("u1", "update_plan", DONE), tool_use("s1", "submit_answer", invented))
    result = ask(QUESTION, client=FakeClient(steps), model="m", as_of=AS_OF)
    assert result.unbacked_amounts == ["Rs. 157"]


def test_data_call_budget(eating_out_rule):
    many = [tool_use(f"d{i}", "list_categories", {}) for i in range(MAX_DATA_CALLS + 1)]
    client = FakeClient([
        response(tool_use("p1", "make_plan", PLAN)),
        response(*many),
        response(tool_use("u1", "update_plan", DONE), tool_use("s1", "submit_answer", ANSWER)),
    ])
    ask(QUESTION, client=client, model="m", as_of=AS_OF)
    results = client.requests[2]["messages"][-1]["content"]
    assert not any(r.get("is_error") for r in results[:MAX_DATA_CALLS])
    assert results[MAX_DATA_CALLS]["is_error"] and "used all" in results[MAX_DATA_CALLS]["content"]


def test_warns_two_rounds_before_the_end_then_gives_up(eating_out_rule):
    loop = response(tool_use("u", "update_plan", {**DONE, "reason": "still thinking"}))
    client = FakeClient([response(tool_use("p1", "make_plan", PLAN))] + [loop] * (MAX_TURNS - 1))
    with pytest.raises(AdviserError, match=f"more than {MAX_TURNS} rounds"):
        ask(QUESTION, client=client, model="m", as_of=AS_OF)
    warned = client.requests[MAX_TURNS - 2]["messages"][-1]["content"][-1]
    assert warned["type"] == "text" and "2 rounds left" in warned["text"]
    final = client.requests[-1]["messages"]
    warnings = [b for m in final if m["role"] == "user" and isinstance(m["content"], list)
                for b in m["content"] if b.get("type") == "text"]
    assert len(warnings) == 1


def test_plain_text_gets_one_nudge_to_plan(eating_out_rule):
    client = FakeClient([response(text("You can afford it."), stop_reason="end_turn"), *plan_then_answer()])
    ask(QUESTION, client=client, model="m", as_of=AS_OF)
    assert "make_plan" in client.requests[1]["messages"][-1]["content"]


def test_two_plain_text_answers_fail(imported):
    client = FakeClient([response(text("..."), stop_reason="end_turn")] * 2)
    with pytest.raises(AdviserError, match="without handing in an answer"):
        ask(QUESTION, client=client, model="m", as_of=AS_OF)


@pytest.mark.parametrize("stop, message", [
    ("refusal", "declined"), ("max_tokens", "stopped early"), ("schema_enforcement_failed", "stopped early"),
])
def test_other_stops_fail_without_running_tools(imported, stop, message):
    client = FakeClient([response(tool_use("p1", "make_plan", PLAN), stop_reason=stop)])
    with pytest.raises(AdviserError, match=message):
        ask(QUESTION, client=client, model="m", as_of=AS_OF)


@pytest.mark.parametrize("question, message", [("   ", "Type a question"), ("x" * 2001, "very long")])
def test_question_checks(imported, question, message):
    with pytest.raises(AdviserError, match=message):
        ask(question, client=FakeClient([]), model="m", as_of=AS_OF)


def test_bad_answer_goes_back_as_an_error(eating_out_rule):
    steps = plan_then_answer()
    steps[2] = response(tool_use("u1", "update_plan", DONE),
                        tool_use("s1", "submit_answer", {**ANSWER, "reasoning": [" "]}))
    steps.append(response(tool_use("s2", "submit_answer", ANSWER)))
    result = ask(QUESTION, client=FakeClient(steps), model="m", as_of=AS_OF)
    assert result.reasoning == ANSWER["reasoning"]


def test_follow_ups_carry_the_conversation(eating_out_rule):
    first = save_answer(ask(QUESTION, client=FakeClient(plan_then_answer()), model="m", as_of=AS_OF))
    conversation = first.conversation
    assert conversation.title == QUESTION and first.position == 1

    client = FakeClient(plan_then_answer())
    follow = ask("What if I spend ₹700 instead?", earlier_turns=conversation.turns,
                 client=client, model="m", as_of=AS_OF)
    messages = client.requests[0]["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert messages[0]["content"] == f"(Asked as of 2026-11-22) {QUESTION}"
    assert ANSWER["answer"] in messages[1]["content"] and ANSWER["reasoning"][0] in messages[1]["content"]
    second = save_answer(follow, conversation)
    assert second.position == 2
    assert AdviserConversation.query.count() == 1 and AdviserTurn.query.count() == 2


def test_default_as_of(imported):
    # Data ends in November, so a December question is answered as of the newest transaction.
    assert default_as_of(date(2026, 12, 25)) == date(2026, 11, 30)
    assert default_as_of(date(2026, 11, 25)) == date(2026, 11, 25)


def test_default_as_of_without_data(app):
    assert default_as_of(date(2026, 12, 25)) == date(2026, 12, 25)


def test_tool_log_lines():
    lines = tool_log_lines([
        {"tool": "make_plan", "input": PLAN, "error": False, "round": 1},
        {"tool": "what_if_spend", "input": WHAT_IF, "error": False, "round": 2},
        {"tool": "update_plan", "input": DONE, "error": True, "round": 3},
    ])
    assert lines == ["round 1: make_plan(2 steps)",
                     "round 2: what_if_spend(amount=1500, category=Eating out, on_date=2026-11-22)",
                     "round 3: update_plan: Both results are in. (error)"]


def test_model_comes_from_env(eating_out_rule, monkeypatch):
    monkeypatch.setenv("FINDISCI_MODEL", "claude-from-env")
    assert ask(QUESTION, client=FakeClient(plan_then_answer()), as_of=AS_OF).model == "claude-from-env"


def test_make_client_without_credentials(monkeypatch, tmp_path):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    with pytest.raises(AdviserError, match="ant auth login"):
        adviser.make_client()
