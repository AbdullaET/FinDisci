from datetime import date
from decimal import Decimal

from findisci.categorize import get_or_create_category
from findisci.extensions import db
from findisci.ingest.service import import_statement_text
from findisci.models import CREDIT, DEBIT, MoneyRule, Transaction
from findisci.rules import days_left, rule_status

NOV = date(2026, 11, 1)


def test_days_left():
    assert days_left(NOV, date(2026, 11, 1)) == 30
    assert days_left(NOV, date(2026, 11, 30)) == 1
    assert days_left(NOV, date(2026, 12, 25)) == 0   # past month
    assert days_left(NOV, date(2026, 10, 15)) == 30  # future month


def _rule(name, limit_paise):
    rule = MoneyRule(name=f"{name} rule", category=get_or_create_category(name),
                     monthly_limit_paise=limit_paise)
    db.session.add(rule)
    db.session.commit()
    return rule


def test_eating_out_rule_on_sample_month(app, owner, sample_text):
    import_statement_text(sample_text, "sample_statement.csv")
    rule = _rule("Eating out", 400000)  # ₹4,000

    status = rule_status(rule, NOV, today=date(2026, 12, 25))

    # Swiggy 1,775 - 150 refund + Zomato 1,301 + Domino's 756 + Starbucks 520
    assert status.spent == Decimal("4202.00")
    assert status.limit == Decimal("4000.00")
    assert status.remaining == Decimal("0.00")
    assert status.percent == 105
    assert status.status == "broken"
    assert status.days_left == 0
    assert status.daily_allowance is None


def test_status_mid_month_and_thresholds(app, owner):
    cat = get_or_create_category("Groceries")
    db.session.add(Transaction(date=date(2026, 11, 3), description="BLINKIT", merchant="BLINKIT",
                               amount_paise=300000, direction=DEBIT, category=cat, source="manual"))
    db.session.commit()
    rule = _rule("Groceries", 1000000)  # ₹10,000

    status = rule_status(rule, NOV, today=date(2026, 11, 11))
    assert (status.status, status.percent, status.days_left) == ("on_track", 30, 20)
    assert status.daily_allowance == Decimal("350.00")  # ₹7,000 over 20 days

    db.session.add(Transaction(date=date(2026, 11, 12), description="DMART", merchant="DMART",
                               amount_paise=500000, direction=DEBIT, category=cat, source="manual"))
    db.session.commit()
    assert rule_status(rule, NOV, today=date(2026, 11, 12)).status == "close"


def test_refunds_never_make_spent_negative(app, owner):
    cat = get_or_create_category("Shopping")
    db.session.add(Transaction(date=date(2026, 11, 3), description="AMAZON REFUND", merchant="AMAZON",
                               amount_paise=99900, direction=CREDIT, category=cat, source="manual"))
    db.session.commit()
    assert rule_status(_rule("Shopping", 500000), NOV, today=date(2026, 11, 5)).spent == Decimal("0.00")


def test_other_months_dont_count(app, owner):
    cat = get_or_create_category("Fun")
    db.session.add(Transaction(date=date(2026, 10, 31), description="PVR", merchant="PVR",
                               amount_paise=50000, direction=DEBIT, category=cat, source="manual"))
    db.session.commit()
    assert rule_status(_rule("Fun", 100000), NOV, today=date(2026, 11, 5)).spent == Decimal("0.00")
