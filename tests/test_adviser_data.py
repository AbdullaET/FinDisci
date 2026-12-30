"""The adviser's two new read tools: the arithmetic happens here, never in the model."""

import json
from datetime import datetime, timedelta

import pytest

from findisci.agent import data
from findisci.agent.tools import ADVISER_DATA_TOOLS, run_tool
from findisci.extensions import db
from findisci.models import Category, Goal, PlannedPurchase


def test_what_if_spend_on_a_rule(eating_out_rule):
    result = data.what_if_spend("1500", "eating out", "2026-11-22")
    assert result["category"] == "Eating out" and result["month"] == "2026-11"
    rule = result["rules"][0]
    assert rule == {
        "rule": "Eating out up to ₹4,000 a month",
        "limit": "4000.00", "spent_so_far": "3232.00", "spent_after": "4732.00",
        "remaining_now": "768.00", "remaining_after": "0.00", "over_by_after": "732.00",
        "status_now": "close", "status_after": "broken", "would_break": True,
        "days_left": 9, "daily_allowance_now": "85.33", "daily_allowance_after": "0.00",
    }
    flow = result["month_so_far"]
    assert flow["money_in"] == "85150.00" and flow["money_out"] == "35877.50"
    assert flow["left_from_income"] == "49272.50" and flow["left_from_income_after"] == "47772.50"


def test_what_if_spend_small_amount_keeps_the_rule(eating_out_rule):
    rule = data.what_if_spend("₹500", "Eating out", "2026-11-22")["rules"][0]
    assert rule["would_break"] is False and rule["status_after"] == "close"
    assert rule["remaining_after"] == "268.00"


def test_what_if_spend_without_a_rule_or_data(imported):
    result = data.what_if_spend("12,000", "Shopping", "2026-11-30")
    assert result["rules"] == []
    assert any("no money rule on Shopping" in n for n in result["notes"])
    empty = data.what_if_spend("12000", None, "2026-12-20")
    assert empty["month_so_far"]["transaction_count"] == 0
    assert empty["month_so_far"]["left_from_income_after"] == "-12000.00"
    assert any("no transactions" in n for n in empty["notes"])
    assert any("No category given" in n for n in empty["notes"])


def test_what_if_spend_counts_cooling_off_and_goals(imported):
    now = datetime(2026, 11, 20, 9)
    db.session.add_all([
        PlannedPurchase(name="Headphones", amount_paise=899900, added_at=now, wait_hours=48,
                        ready_at=now + timedelta(hours=48),
                        category=Category.query.filter_by(name="Shopping").one()),
        Goal(name="Trip", target_paise=5000000, saved_paise=1200000),
    ])
    db.session.commit()
    result = data.what_if_spend("1000", "Shopping", "2026-11-22")
    assert result["cooling_off_waiting"] == {"items": 1, "total": "8999.00"}
    assert result["goals_left_to_save"] == "38000.00"


@pytest.mark.parametrize("amount, message", [
    ("twelve thousand", "rupee amount"), ("0", "more than zero"), ("-5", "more than zero"),
    (None, "rupee amount"), (True, "rupee amount"), ("200000000", "10 crore"),
])
def test_what_if_spend_bad_amounts(imported, amount, message):
    with pytest.raises(data.ToolInputError, match=message):
        data.what_if_spend(amount, None, "2026-11-22")


def test_what_if_spend_bad_category_lists_the_real_ones(imported):
    with pytest.raises(data.ToolInputError, match="Categories are: .*Eating out"):
        data.what_if_spend("100", "Gadgets", "2026-11-22")


def test_monthly_history(imported):
    result = data.monthly_history("2026-12", 3, "Eating out")
    assert [m["month"] for m in result["months"]] == ["2026-10", "2026-11", "2026-12"]
    november = result["months"][1]
    assert november["category_spent"] == "4202.00" and november["money_out"] == "52232.50"
    assert result["months_with_data"] == 1
    assert result["average_money_out"] == "52232.50"
    assert result["average_category_spent"] == "4202.00"


def test_monthly_history_averages_round_half_up():
    assert data._average_paise([100, 101]) == 101
    assert data._average_paise([100, 100, 101]) == 100
    assert data._average_paise([]) is None


def test_monthly_history_defaults_and_errors(imported):
    result = data.monthly_history("2026-11", None, None)
    assert len(result["months"]) == 3 and result["category"] is None
    assert "category_spent" not in result["months"][0]
    with pytest.raises(data.ToolInputError, match="YYYY-MM"):
        data.monthly_history("Nov", 3)
    with pytest.raises(data.ToolInputError, match="1 to 12"):
        data.monthly_history("2026-11", 13)


def test_new_tools_run_through_the_dispatcher(eating_out_rule):
    names = {t["name"] for t in ADVISER_DATA_TOOLS}
    assert names == {"what_if_spend", "get_monthly_history", "get_nudges"}
    text, is_error = run_tool("what_if_spend", {"amount": "1500", "category": "Eating out",
                                                "on_date": "2026-11-22"})
    assert not is_error and json.loads(text)["rules"][0]["would_break"] is True
    text, is_error = run_tool("get_monthly_history", {"end_month": "2026-11", "months": None,
                                                      "category": None})
    assert not is_error and json.loads(text)["months_with_data"] == 1
    text, is_error = run_tool("what_if_spend", {"amount": "abc", "category": None, "on_date": "2026-11-22"})
    assert is_error and "rupee amount" in text
