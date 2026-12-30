"""When FinDisci speaks up: candidates, dedupe, priority and the daily cap."""

from datetime import datetime, timedelta

from findisci import nudges
from findisci.extensions import db
from findisci.models import Category, MoneyRule, Nudge, PlannedPurchase, utc_naive

NOV_24 = datetime(2026, 11, 24, 9, 0)   # Eating out is close: ₹3,232 of ₹4,000
NOV_30 = datetime(2026, 11, 30, 20, 0)  # Eating out is over: ₹4,202
DEC_3 = datetime(2026, 12, 3, 9, 0)     # November is over


def keys(result):
    return [n.dedupe_key for n in result.created]


def test_close_rule_gets_one_nudge_with_exact_figures(eating_out_rule):
    result = nudges.check(NOV_24)
    assert keys(result) == [f"rule:{eating_out_rule.id}:2026-11:close"]
    message = result.created[0].message
    assert "is at 80% with 7 days left" in message
    assert "₹3,232.00 of ₹4,000.00 spent, ₹768.00 to go (₹109.71 a day)" in message
    assert result.created[0].endpoint_args == {"month": "2026-11"}


def test_the_same_thing_is_never_said_twice(eating_out_rule):
    assert len(nudges.check(NOV_24).created) == 1
    assert nudges.check(NOV_24 + timedelta(hours=1)).created == []
    assert Nudge.query.count() == 1


def test_going_over_replaces_the_close_nudge(eating_out_rule):
    close = nudges.check(NOV_24).created[0]
    result = nudges.check(NOV_30)
    assert keys(result) == [f"rule:{eating_out_rule.id}:2026-11:broken"]
    assert "over by ₹202.00" in result.created[0].message
    assert db.session.get(Nudge, close.id).dismissed_at is not None
    assert [n.kind for n in nudges.open_nudges()] == ["rule_broken"]


def test_last_month_speaks_only_if_broken_and_the_rule_existed(eating_out_rule):
    # The fixture's rule was made today, after November ended: nothing to say.
    assert nudges.check(DEC_3).created == []

    eating_out_rule.created_at = datetime(2026, 10, 1)
    db.session.commit()
    result = nudges.check(DEC_3)
    assert keys(result) == [f"rule:{eating_out_rule.id}:2026-11:broken"]
    assert result.created[0].message.startswith("Eating out up to ₹4,000 a month ended November 2026 over")


def test_a_past_month_that_ended_close_held(imported):
    rule = MoneyRule(name="Eating out up to ₹4,500", category=Category.query.filter_by(name="Eating out").one(),
                     monthly_limit_paise=450000, created_at=datetime(2026, 10, 1))
    db.session.add(rule)
    db.session.commit()
    # ₹4,202 of ₹4,500 is "close", but November is over and the rule held.
    assert nudges.check(DEC_3).created == []


def _purchase(name, hours_ago, wait=48, amount=1800000, base=DEC_3):
    added = utc_naive(base) - timedelta(hours=hours_ago)
    item = PlannedPurchase(name=name, amount_paise=amount, added_at=added, wait_hours=wait,
                           ready_at=added + timedelta(hours=wait))
    db.session.add(item)
    db.session.commit()
    return item


def test_cooling_off_item_speaks_when_its_wait_is_over(app, owner):
    early = _purchase("Headphones", hours_ago=47)
    assert nudges.check(DEC_3).created == []
    result = nudges.check(DEC_3 + timedelta(hours=2))
    assert keys(result) == [f"purchase:{early.id}:ready"]
    assert result.created[0].message == "Headphones (₹18,000.00) has waited 48 hours. Do you still want it?"


def test_daily_cap_says_the_most_important_first_and_holds_the_rest(eating_out_rule):
    for i in range(3):
        _purchase(f"Thing {i}", hours_ago=100, base=NOV_30)
    result = nudges.check(NOV_30)
    assert len(result.created) == nudges.MAX_NUDGES_PER_DAY
    assert result.created[0].kind == "rule_broken"
    assert result.held == 1
    # Same day: no room left, so nothing more is said.
    assert nudges.check(NOV_30 + timedelta(minutes=30)).created == []
    # Next day the held one is said, if still true.
    later = nudges.check(NOV_30 + timedelta(days=1))
    assert [n.kind for n in later.created] == ["cooling_off_ready"]


def test_held_nudges_that_stop_being_true_are_never_said(app, owner):
    item = _purchase("Phone", hours_ago=100)
    nudges.speak_up(nudges.find_candidates(DEC_3), DEC_3, cap=0)
    item.status = "dropped"
    db.session.commit()
    assert nudges.check(DEC_3 + timedelta(days=1)).created == []


def test_dismiss(eating_out_rule):
    nudge = nudges.check(NOV_24).created[0]
    nudges.dismiss(nudge)
    db.session.commit()
    assert nudges.open_nudges() == []
