"""The read-only data tools that both the agent and the MCP server use."""

from datetime import date

import pytest

from findisci.agent import data
from findisci.agent.data import ToolInputError

WEEK = ("2026-11-16", "2026-11-22")  # Monday to Sunday in the sample month


def test_spending_summary_for_a_week(imported):
    summary = data.spending_summary(*WEEK)
    assert summary["money_out"] == "2530.00"
    assert summary["money_in"] == "0.00"
    assert summary["transaction_count"] == 5
    by_category = {row["category"]: row["net_spent"] for row in summary["spending_by_category"]}
    assert by_category["Eating out"] == "987.00"
    assert by_category["Uncategorized"] == "800.00"
    assert "Income" not in by_category


def test_spending_summary_nets_refunds_and_skips_income(imported):
    summary = data.spending_summary("2026-11-01", "2026-11-30")
    by_category = {row["category"]: row["net_spent"] for row in summary["spending_by_category"]}
    assert by_category["Eating out"] == "4202.00"  # same figure as the dashboard
    assert summary["money_in"] == "85262.00"
    assert "Income" not in by_category


def test_transactions_filter_by_category_and_limit(imported):
    result = data.get_transactions("2026-11-01", "2026-11-30", "eating out", 3)
    assert result["total_matching"] == 9
    assert result["returned"] == 3 and result["truncated"] is True
    assert [t["date"] for t in result["transactions"]] == ["2026-11-28", "2026-11-25", "2026-11-21"]
    assert {t["category"] for t in result["transactions"]} == {"Eating out"}
    refund = data.get_transactions("2026-11-13", "2026-11-13")["transactions"][0]
    assert refund["direction"] == "in" and refund["amount"] == "150.00"


def test_rule_status_as_of_counts_only_up_to_that_day(eating_out_rule):
    week_end = data.rule_status("2026-11", "2026-11-22")["rules"][0]
    assert week_end["spent"] == "3232.00"
    assert week_end["status"] == "close"
    assert week_end["remaining"] == "768.00"
    assert week_end["over_by"] == "0.00"
    assert week_end["days_left"] == 9

    whole_month = data.rule_status("2026-11")["rules"][0]
    assert whole_month["spent"] == "4202.00"
    assert whole_month["status"] == "broken"
    assert whole_month["over_by"] == "202.00"
    assert whole_month["remaining"] == "0.00"


def test_rule_status_with_no_rules(imported):
    assert data.rule_status("2026-11", "2026-11-22")["rules"] == []


@pytest.mark.parametrize("call, message", [
    (lambda: data.spending_summary("16/11/2026", "2026-11-22"), "YYYY-MM-DD"),
    (lambda: data.spending_summary("2026-11-22", "2026-11-16"), "before start_date"),
    (lambda: data.spending_summary("2025-01-01", "2026-11-22"), "at most 366 days"),
    (lambda: data.get_transactions(*WEEK, "Pizza"), "No category called 'Pizza'"),
    (lambda: data.get_transactions(*WEEK, None, 0), "limit"),
    (lambda: data.get_transactions(*WEEK, None, 500), "limit"),
    (lambda: data.rule_status("November"), "YYYY-MM"),
])
def test_bad_input_explains_itself(imported, call, message):
    with pytest.raises(ToolInputError, match=message):
        call()


def test_goals_and_categories(app, owner):
    from findisci.extensions import db
    from findisci.models import Goal

    db.session.add(Goal(name="Emergency fund", target_paise=10000000, saved_paise=2500000))
    db.session.commit()
    goal = data.list_goals()["goals"][0]
    assert goal == {"goal": "Emergency fund", "target": "100000.00", "saved": "25000.00",
                    "left_to_save": "75000.00"}
    assert "Eating out" in data.list_categories()["categories"]


def test_week_bounds_and_default_week(imported):
    assert data.week_bounds(date(2026, 11, 19)) == (date(2026, 11, 16), date(2026, 11, 22))
    # Newest sample transaction is 30 Nov, so a review in late December looks at that week.
    assert data.default_review_week(date(2026, 12, 25)) == date(2026, 11, 30)
    # Otherwise the last full week.
    assert data.default_review_week(date(2026, 12, 2)) == date(2026, 11, 23)


def test_default_week_with_no_data(app):
    assert data.default_review_week(date(2026, 12, 25)) == date(2026, 12, 14)
