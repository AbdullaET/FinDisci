"""Read-only questions an agent can ask about your money.

These functions are the single source of numbers for both the weekly review
agent (``tools.py``) and the MCP server (``findisci/mcp_server.py``). Every
figure comes from the database and the rules engine; the model only reads them.

Each function returns plain JSON-ready dicts. Amounts are rupee strings with two
decimals (``"4202.00"``), so nothing is lost to floating point on the way out.
Bad input raises ``ToolInputError`` with a message the model can act on.
"""

from datetime import date, timedelta

from sqlalchemy import case, func

from ..extensions import db
from ..models import (CREDIT, DEBIT, PURCHASE_WAITING, Category, Goal, MoneyRule,
                      PlannedPurchase, Transaction, utc_naive)
from ..money import from_paise
from ..periods import parse_month
from ..rules import rule_status as _rule_status

MAX_RANGE_DAYS = 366
DEFAULT_LIMIT = 50
MAX_LIMIT = 200


class ToolInputError(ValueError):
    """The caller (usually the model) asked for something invalid."""


def rupees(paise: int) -> str:
    return f"{from_paise(paise):.2f}"


def _parse_date(value, field: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        raise ToolInputError(f"{field} must be a date written YYYY-MM-DD, got {value!r}.") from None


def _parse_range(start_date, end_date):
    start = _parse_date(start_date, "start_date")
    end = _parse_date(end_date, "end_date")
    if end < start:
        raise ToolInputError("end_date is before start_date.")
    if (end - start).days >= MAX_RANGE_DAYS:
        raise ToolInputError(f"Ask for at most {MAX_RANGE_DAYS} days at a time.")
    return start, end


def _category(name: str) -> Category:
    category = Category.query.filter(func.lower(Category.name) == name.strip().lower()).first()
    if category is None:
        names = ", ".join(c.name for c in Category.query.order_by(Category.name))
        raise ToolInputError(f"No category called {name!r}. Categories are: {names}.")
    return category


def list_categories() -> dict:
    """Category names, so a caller can filter by one."""
    return {"categories": [c.name for c in Category.query.order_by(Category.name)]}


def spending_summary(start_date, end_date) -> dict:
    """Money in, money out and net spending per category between two dates (inclusive).

    Refunds come off the category they land in, the same netting the dashboard
    and the rules engine use. Income isn't listed as spending.
    """
    start, end = _parse_range(start_date, end_date)
    in_range = (Transaction.date >= start, Transaction.date <= end)

    def total(direction):
        return db.session.query(func.coalesce(func.sum(Transaction.amount_paise), 0)).filter(
            Transaction.direction == direction, *in_range).scalar()

    net = func.sum(case(
        (Transaction.direction == DEBIT, Transaction.amount_paise),
        else_=-Transaction.amount_paise,
    ))
    rows = (
        db.session.query(Category.name, net, func.count(Transaction.id))
        .join(Transaction.category)
        .filter(Category.name != "Income", *in_range)
        .group_by(Category.name)
        .having(net > 0)
        .order_by(net.desc(), Category.name)
        .all()
    )
    return {
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "currency": "INR",
        "money_out": rupees(total(DEBIT)),
        "money_in": rupees(total(CREDIT)),
        "transaction_count": Transaction.query.filter(*in_range).count(),
        "spending_by_category": [
            {"category": name, "net_spent": rupees(paise), "transactions": count}
            for name, paise, count in rows
        ],
    }


def get_transactions(start_date, end_date, category=None, limit=None) -> dict:
    """Transactions between two dates, newest first, optionally for one category."""
    start, end = _parse_range(start_date, end_date)
    if limit is None:
        limit = DEFAULT_LIMIT
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LIMIT:
        raise ToolInputError(f"limit must be a whole number from 1 to {MAX_LIMIT}.")

    query = Transaction.query.filter(Transaction.date >= start, Transaction.date <= end)
    if category:
        query = query.filter(Transaction.category_id == _category(category).id)
    matching = query.count()
    rows = query.order_by(Transaction.date.desc(), Transaction.id.desc()).limit(limit).all()
    return {
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "category": category or None,
        "currency": "INR",
        "total_matching": matching,
        "returned": len(rows),
        "truncated": matching > len(rows),
        "transactions": [
            {
                "date": t.date.isoformat(),
                "merchant": t.merchant,
                "description": t.description,
                "amount": rupees(t.amount_paise),
                "direction": "out" if t.direction == DEBIT else "in",
                "category": t.category.name,
            }
            for t in rows
        ],
    }


def rule_status(month, as_of=None) -> dict:
    """Every money rule for a month: limit, spent, remaining, over by, days left, status.

    With ``as_of``, spending counts only up to that day and days left count from
    it, so the figures read as they stood then. A weekly review passes the
    week's last day. Without it, the whole month counts and days left are from today.
    """
    month_start = month if isinstance(month, date) else parse_month(month)
    if month_start is None:
        raise ToolInputError(f"month must be written YYYY-MM, got {month!r}.")
    month_start = month_start.replace(day=1)
    as_of_day = _parse_date(as_of, "as_of") if as_of else None

    rules = []
    for rule in MoneyRule.query.order_by(MoneyRule.id):
        s = _rule_status(rule, month_start, as_of=as_of_day)
        spent_paise = int(s.spent * 100)
        limit_paise = rule.monthly_limit_paise
        rules.append({
            "rule": rule.name,
            "category": rule.category.name,
            "limit": f"{s.limit:.2f}",
            "spent": f"{s.spent:.2f}",
            "remaining": f"{s.remaining:.2f}",
            "over_by": rupees(max(spent_paise - limit_paise, 0)),
            "percent_used": s.percent,
            "status": s.status,
            "days_left": s.days_left,
            "daily_allowance": None if s.daily_allowance is None else f"{s.daily_allowance:.2f}",
        })
    return {
        "month": month_start.strftime("%Y-%m"),
        "as_of": as_of_day.isoformat() if as_of_day else None,
        "currency": "INR",
        "status_meanings": {"on_track": "under 80% of the limit",
                            "close": "80% of the limit or more",
                            "broken": "over the limit"},
        "rules": rules,
    }


def list_goals() -> dict:
    """Savings goals with target, saved so far and what's left."""
    return {
        "currency": "INR",
        "goals": [
            {
                "goal": g.name,
                "target": rupees(g.target_paise),
                "saved": rupees(g.saved_paise),
                "left_to_save": rupees(max(g.target_paise - g.saved_paise, 0)),
            }
            for g in Goal.query.order_by(Goal.id)
        ],
    }


def cooling_off_list(now=None) -> dict:
    """Planned purchases still waiting, oldest first, and whether each wait is over."""
    moment = utc_naive(now)
    items = (PlannedPurchase.query.filter_by(status=PURCHASE_WAITING)
             .order_by(PlannedPurchase.added_at).all())
    return {
        "currency": "INR",
        "waiting": [
            {
                "item": p.name,
                "amount": rupees(p.amount_paise),
                "category": p.category.name if p.category else None,
                "added_on": p.added_at.date().isoformat(),
                "wait_hours": p.wait_hours,
                "wait_over": moment >= p.ready_at,
            }
            for p in items
        ],
    }


def week_bounds(day: date):
    """The Monday-to-Sunday week that contains ``day``."""
    monday = day - timedelta(days=day.weekday())
    return monday, monday + timedelta(days=6)


def default_review_week(today: date | None = None) -> date:
    """Monday of the week to review when none is given.

    The last full week before today, unless your newest transaction is older
    than that; then the week of your newest transaction, so a review right
    after importing last month's statement has data to talk about.
    """
    today = today or date.today()
    last_full_week, _ = week_bounds(today - timedelta(days=7))
    newest = db.session.query(func.max(Transaction.date)).scalar()
    if newest is not None and newest < last_full_week:
        return week_bounds(newest)[0]
    return last_full_week
