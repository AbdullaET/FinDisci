"""The weekly review agent's tool-calling loop, run against a scripted fake model."""

import json
from datetime import date

import pytest

from findisci.agent.review import (FALLBACK_BETA, ReviewError, save_review,
                                   unbacked_amounts, write_weekly_review)
from findisci.models import WeeklyReview
from tests.fake_anthropic import FakeClient, response, text, tool_use

MONDAY = date(2026, 11, 16)

GOOD_REVIEW = {
    "summary": "A quiet week. Eating out reached ₹3,232 of its ₹4,000 limit by Sunday.",
    "rules_held": [],
    "rules_slipped": [{"rule": "Eating out up to ₹4,000 a month",
                       "note": "Swiggy and Starbucks brought it to ₹3,232, with ₹768 left for 9 days."}],
    "suggestion": "Cook at home on two weeknights so the last ₹768 lasts the month.",
    "speak_up": True,
}


def test_full_loop_reads_data_then_submits(eating_out_rule):
    client = FakeClient([
        response(text("Let me look at your rules."),
                 tool_use("t1", "get_rule_status", {"month": "2026-11", "as_of": "2026-11-22"}),
                 tool_use("t2", "get_spending_summary", {"start_date": "2026-11-16", "end_date": "2026-11-22"})),
        response(tool_use("t3", "submit_review", GOOD_REVIEW)),
    ])
    draft = write_weekly_review(MONDAY, client=client, model="test-model", today=date(2026, 12, 25))

    assert draft.week_start == MONDAY and draft.week_end == date(2026, 11, 22)
    assert draft.summary == GOOD_REVIEW["summary"]
    assert draft.rules_slipped[0]["rule"] == "Eating out up to ₹4,000 a month"
    assert draft.unbacked_amounts == []
    assert [entry["tool"] for entry in draft.tool_log] == ["get_rule_status", "get_spending_summary"]

    first, second = client.requests
    assert first["model"] == "test-model"
    assert first["betas"] == [FALLBACK_BETA] and first["fallbacks"] == "default"
    assert first["output_config"] == {"effort": "medium"}
    assert "2026-11-16 (Monday) to 2026-11-22 (Sunday)" in first["messages"][0]["content"]
    assert {t["name"] for t in first["tools"]} >= {"get_rule_status", "submit_review"}

    # Second request: the assistant turn, then one user turn holding both results.
    assistant, results = second["messages"][1], second["messages"][2]
    assert assistant["role"] == "assistant"
    assert results["role"] == "user"
    assert [r["tool_use_id"] for r in results["content"]] == ["t1", "t2"]
    rule = json.loads(results["content"][0]["content"])["rules"][0]
    assert rule["spent"] == "3232.00" and rule["status"] == "close"


def test_tool_errors_go_back_and_the_model_can_retry(eating_out_rule):
    client = FakeClient([
        response(tool_use("t1", "get_rule_status", {"month": "Nov 2026", "as_of": None})),
        response(tool_use("t2", "get_rule_status", {"month": "2026-11", "as_of": "2026-11-22"})),
        response(tool_use("t3", "submit_review", GOOD_REVIEW)),
    ])
    draft = write_weekly_review(MONDAY, client=client, model="m")
    error_result = client.requests[1]["messages"][-1]["content"][0]
    assert error_result["is_error"] is True and "YYYY-MM" in error_result["content"]
    assert [e["error"] for e in draft.tool_log] == [True, False]
    assert draft.unbacked_amounts == []


def test_invented_figures_are_flagged(eating_out_rule):
    invented = {**GOOD_REVIEW, "summary": "You spent ₹5,000 more than last week, or Rs. 1,234.50 a day."}
    client = FakeClient([
        response(tool_use("t1", "get_rule_status", {"month": "2026-11", "as_of": "2026-11-22"})),
        response(tool_use("t2", "submit_review", invented)),
    ])
    draft = write_weekly_review(MONDAY, client=client, model="m")
    assert draft.unbacked_amounts == ["₹5,000", "Rs. 1,234.50"]


def test_plain_text_answer_gets_one_nudge(eating_out_rule):
    client = FakeClient([
        response(text("Here is your review: ..."), stop_reason="end_turn"),
        response(tool_use("t1", "submit_review", {**GOOD_REVIEW, "summary": "A quiet week."})),
    ])
    draft = write_weekly_review(MONDAY, client=client, model="m")
    assert draft.summary == "A quiet week."
    assert "submit_review" in client.requests[1]["messages"][-1]["content"]


def test_two_plain_text_answers_fail(imported):
    client = FakeClient([response(text("..."), stop_reason="end_turn")] * 2)
    with pytest.raises(ReviewError, match="without handing in a review"):
        write_weekly_review(MONDAY, client=client, model="m")


@pytest.mark.parametrize("stop, message", [
    ("refusal", "declined"),
    ("max_tokens", "stopped early"),
    ("schema_enforcement_failed", "stopped early"),
])
def test_other_stops_fail_without_running_tools(imported, stop, message):
    client = FakeClient([response(tool_use("t1", "submit_review", GOOD_REVIEW), stop_reason=stop)])
    with pytest.raises(ReviewError, match=message):
        write_weekly_review(MONDAY, client=client, model="m")


def test_bad_submission_is_returned_as_an_error(imported):
    client = FakeClient([
        response(tool_use("t1", "submit_review", {**GOOD_REVIEW, "summary": "  "})),
        response(tool_use("t2", "submit_review", GOOD_REVIEW)),
    ])
    draft = write_weekly_review(MONDAY, client=client, model="m")
    first_result = client.requests[1]["messages"][-1]["content"][0]
    assert first_result["is_error"] and "summary" in first_result["content"]
    assert draft.summary == GOOD_REVIEW["summary"]


def test_gives_up_after_max_turns(imported):
    loop = response(tool_use("t", "list_categories", {}))
    client = FakeClient([loop] * 12)
    with pytest.raises(ReviewError, match="more than 12 rounds"):
        write_weekly_review(MONDAY, client=client, model="m")


def test_model_comes_from_env(imported, monkeypatch):
    monkeypatch.setenv("FINDISCI_MODEL", "claude-from-env")
    client = FakeClient([response(tool_use("t1", "submit_review", GOOD_REVIEW))])
    assert write_weekly_review(MONDAY, client=client).model == "claude-from-env"


def test_save_review(imported):
    client = FakeClient([response(tool_use("t1", "submit_review", GOOD_REVIEW))])
    review = save_review(write_weekly_review(MONDAY, client=client, model="m"))
    stored = WeeklyReview.query.one()
    assert stored.id == review.id and stored.suggestion_status == "pending"
    assert stored.rules_slipped == GOOD_REVIEW["rules_slipped"]


def test_unbacked_amounts_matching():
    outputs = ['{"spent": "3232.00", "limit": "4000.00", "rule": "Eating out up to ₹4,000 a month"}']
    assert unbacked_amounts("₹3,232 of ₹4,000, INR 4000.00", outputs) == []
    assert unbacked_amounts("₹3,233 and ₹3,233 again", outputs) == ["₹3,233"]
    assert unbacked_amounts("no money mentioned, 12 days", outputs) == []


def test_submission_without_speak_up_is_returned_as_an_error(imported):
    missing = {k: v for k, v in GOOD_REVIEW.items() if k != "speak_up"}
    client = FakeClient([
        response(tool_use("t1", "submit_review", missing)),
        response(tool_use("t2", "submit_review", {**GOOD_REVIEW, "speak_up": False})),
    ])
    draft = write_weekly_review(MONDAY, client=client)
    error = client.requests[1]["messages"][-1]["content"][0]
    assert error["is_error"] and "speak_up" in error["content"]
    assert draft.speak_up is False and draft.trigger == "page"
