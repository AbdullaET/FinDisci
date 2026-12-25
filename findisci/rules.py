"""Rules engine. All money math lives here and in SQL, never in an AI model."""

import calendar
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import case, func

from .extensions import db
from .models import CREDIT, DEBIT, MoneyRule, Transaction
from .money import TWO_PLACES, from_paise

CLOSE_RATIO = Decimal("0.8")  # "close" from 80% of the limit


def month_bounds(month_start: date):
    last_day = calendar.monthrange(month_start.year, month_start.month)[1]
    return month_start.replace(day=1), month_start.replace(day=last_day)


def days_left(month_start: date, today: date) -> int:
    """Days left in the month including today; 0 for a past month."""
    first, last = month_bounds(month_start)
    if today < first:
        return last.day
    if today > last:
        return 0
    return last.day - today.day + 1


def net_spent_paise(category_id: int, month_start: date, until: date | None = None) -> int:
    """Money out minus refunds in, for a category in a month, never below zero.

    ``until`` stops counting after that day, to see the month as it stood then.
    """
    first, last = month_bounds(month_start)
    if until is not None:
        last = min(last, until)
    signed = case(
        (Transaction.direction == DEBIT, Transaction.amount_paise),
        (Transaction.direction == CREDIT, -Transaction.amount_paise),
        else_=0,
    )
    total = db.session.query(func.coalesce(func.sum(signed), 0)).filter(
        Transaction.category_id == category_id,
        Transaction.date >= first,
        Transaction.date <= last,
    ).scalar()
    return max(int(total), 0)


def status_for(spent_paise: int, limit_paise: int) -> str:
    """on_track under 80% of the limit, close from 80%, broken over the limit."""
    if spent_paise > limit_paise:
        return "broken"
    if spent_paise >= limit_paise * CLOSE_RATIO:
        return "close"
    return "on_track"


@dataclass
class RuleStatus:
    rule: MoneyRule
    month: date
    spent: Decimal
    limit: Decimal
    remaining: Decimal
    percent: int
    days_left: int
    daily_allowance: Decimal | None
    status: str  # on_track, close or broken

    @property
    def over_by(self) -> Decimal:
        """How far past the limit, or zero."""
        return max(self.spent - self.limit, Decimal("0.00"))

    @property
    def label(self):
        return {"on_track": "On track", "close": "Close to the limit",
                "broken": "Over the limit"}[self.status]


def rule_status(rule: MoneyRule, month_start: date, today: date | None = None,
                as_of: date | None = None) -> RuleStatus:
    """Where a rule stands. ``as_of`` counts spending only up to that day and
    counts days left from it, so a past week can be seen as it stood then."""
    if as_of is not None:
        today = as_of
    today = today or date.today()
    spent_paise = net_spent_paise(rule.category_id, month_start, until=as_of)
    limit_paise = rule.monthly_limit_paise
    remaining_paise = max(limit_paise - spent_paise, 0)
    left = days_left(month_start, today)

    status = status_for(spent_paise, limit_paise)

    allowance = None
    if left > 0:
        allowance = (from_paise(remaining_paise) / left).quantize(TWO_PLACES)

    return RuleStatus(
        rule=rule, month=month_start.replace(day=1), spent=from_paise(spent_paise),
        limit=from_paise(limit_paise), remaining=from_paise(remaining_paise),
        percent=int(spent_paise * 100 // limit_paise), days_left=left,
        daily_allowance=allowance, status=status,
    )


def all_rule_statuses(month_start: date, today: date | None = None):
    rules = MoneyRule.query.order_by(MoneyRule.id).all()
    return [rule_status(rule, month_start, today) for rule in rules]
