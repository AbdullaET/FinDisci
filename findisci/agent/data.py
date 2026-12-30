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
from ..models import (CREDIT, DEBIT, PURCHASE_WAITING, Category, Goal, MoneyRule, Nudge,
                      PlannedPurchase, Transaction, utc_naive)
from ..money import TWO_PLACES, from_paise, to_paise
from ..periods import parse_month
from ..rules import month_bounds, net_spent_paise, status_for
from ..rules import rule_status as _rule_status

MAX_RANGE_DAYS = 366
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_HISTORY_MONTHS = 12
DEFAULT_NUDGES = 10
MAX_NUDGES = 50
MAX_WHAT_IF_PAISE = 10_00_00_000_00  # ₹10 crore: anything bigger is a typo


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


def list_nudges(include_dismissed=None, limit=None) -> dict:
    """Nudges FinDisci has already shown, most important first, then newest.

    This only reads the ``nudges`` table. It never runs the nudge check
    (``nudges.check``), because that saves new nudges, and an agent's tools
    must not change your data. A nudge's message quotes the figures as they
    were when it was said, so the result tells the caller to fetch current
    figures with ``get_rule_status``. Like every query here, it sees only the
    current user's nudges (``findisci/owner.py`` adds that filter).
    """
    if limit is None:
        limit = DEFAULT_NUDGES
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_NUDGES:
        raise ToolInputError(f"limit must be a whole number from 1 to {MAX_NUDGES}.")
    if include_dismissed is not None and not isinstance(include_dismissed, bool):
        raise ToolInputError("include_dismissed must be true, false or null.")

    query = Nudge.query
    if not include_dismissed:
        query = query.filter(Nudge.dismissed_at.is_(None))
    matching = query.count()
    rows = (query.order_by(Nudge.dismissed_at.is_not(None), Nudge.priority,
                           Nudge.created_at.desc(), Nudge.id.desc())
            .limit(limit).all())
    return {
        "include_dismissed": bool(include_dismissed),
        "total_matching": matching,
        "returned": len(rows),
        "truncated": matching > len(rows),
        "note": ("Each message quotes figures as they were on said_on. "
                 "Call get_rule_status for the figures as they are now."),
        "nudges": [
            {
                "said_on": n.created_at.date().isoformat(),
                "kind": n.kind,
                "message": n.message,
                "dismissed": n.dismissed_at is not None,
            }
            for n in rows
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


# --- Milestone 4: questions the adviser asks -------------------------------
#
# "Can I afford X?" needs arithmetic: what's left after X, whether X breaks a
# rule, what a typical month looks like. The ground rule says the model never
# does that arithmetic, so these two tools do it in code and hand back the
# results ready to quote.


def _parse_amount(value) -> int:
    """A positive rupee amount from the model: 12000, "12000", "12,000" or "₹12,000"."""
    if isinstance(value, bool) or value is None:
        raise ToolInputError(f"amount must be a rupee amount such as 12000 or \"12000.50\", got {value!r}.")
    text = str(value).replace("₹", "").replace(",", "").strip()
    try:
        paise = to_paise(text)
    except ValueError:
        raise ToolInputError(f"amount must be a rupee amount such as 12000 or \"12000.50\", got {value!r}.") from None
    if paise <= 0:
        raise ToolInputError("amount must be more than zero.")
    if paise > MAX_WHAT_IF_PAISE:
        raise ToolInputError("amount is over ₹10 crore; check the figure.")
    return paise


def _month_flow(first: date, last: date) -> tuple[int, int, int]:
    """(money in, money out, transaction count) in paise between two dates."""
    def total(direction):
        return db.session.query(func.coalesce(func.sum(Transaction.amount_paise), 0)).filter(
            Transaction.direction == direction, Transaction.date >= first, Transaction.date <= last).scalar()

    count = Transaction.query.filter(Transaction.date >= first, Transaction.date <= last).count()
    return int(total(CREDIT)), int(total(DEBIT)), count


def _average_paise(values: list[int]) -> int | None:
    """Mean of whole paise, rounded half up, or None for no values."""
    if not values:
        return None
    n = len(values)
    return (2 * sum(values) + n) // (2 * n)


def _per_day(paise: int, days: int) -> str | None:
    """Rupees per day, rounded the way the rules engine rounds its daily allowance."""
    if not days:
        return None
    return f"{(from_paise(paise) / days).quantize(TWO_PLACES)}"


def what_if_spend(amount, category, on_date) -> dict:
    """What a planned spend would do to this month, worked out in code.

    For every rule on the category: spent so far, what spending ``amount`` would
    bring it to, what's left after, whether it would break, and the daily
    allowance for the rest of the month before and after. Also the month's money
    in and out so far, what's left of this month's income after the spend, what's
    waiting on the cooling-off list and what's left to save for goals.
    """
    paise = _parse_amount(amount)
    day = _parse_date(on_date, "on_date")
    month_start = day.replace(day=1)
    first, last = month_bounds(month_start)
    cat = _category(category) if category else None

    rules = []
    if cat is not None:
        for rule in MoneyRule.query.filter_by(category_id=cat.id).order_by(MoneyRule.id):
            limit = rule.monthly_limit_paise
            spent = net_spent_paise(rule.category_id, month_start, until=day)
            after = spent + paise
            days_left = _rule_status(rule, month_start, as_of=day).days_left
            remaining_now = max(limit - spent, 0)
            remaining_after = max(limit - after, 0)
            rules.append({
                "rule": rule.name,
                "limit": rupees(limit),
                "spent_so_far": rupees(spent),
                "spent_after": rupees(after),
                "remaining_now": rupees(remaining_now),
                "remaining_after": rupees(remaining_after),
                "over_by_after": rupees(max(after - limit, 0)),
                "status_now": status_for(spent, limit),
                "status_after": status_for(after, limit),
                "would_break": after > limit,
                "days_left": days_left,
                "daily_allowance_now": _per_day(remaining_now, days_left),
                "daily_allowance_after": _per_day(remaining_after, days_left),
            })

    money_in, money_out, count = _month_flow(first, day)
    left_now = money_in - money_out
    waiting = PlannedPurchase.query.filter_by(status=PURCHASE_WAITING).all()
    waiting_paise = sum(p.amount_paise for p in waiting)
    goals_left = sum(max(g.target_paise - g.saved_paise, 0) for g in Goal.query.all())

    notes = []
    if cat is None:
        notes.append("No category given, so no rule was checked.")
    elif not rules:
        notes.append(f"There is no money rule on {cat.name}, so no limit applies to it.")
    if count == 0:
        notes.append(f"There are no transactions from {first.isoformat()} to {day.isoformat()}, "
                     "so this month's figures are all zero. A statement may not be imported yet.")
    notes.append("money_out counts every debit, including rent, transfers to savings and cash "
                 "withdrawals, so left_from_income is cash flow, not spare money.")

    return {
        "amount": rupees(paise),
        "category": cat.name if cat else None,
        "on_date": day.isoformat(),
        "month": month_start.strftime("%Y-%m"),
        "currency": "INR",
        "rules": rules,
        "month_so_far": {
            "from": first.isoformat(),
            "to": min(day, last).isoformat(),
            "transaction_count": count,
            "money_in": rupees(money_in),
            "money_out": rupees(money_out),
            "left_from_income": rupees(left_now),
            "left_from_income_after": rupees(left_now - paise),
        },
        "cooling_off_waiting": {"items": len(waiting), "total": rupees(waiting_paise)},
        "goals_left_to_save": rupees(goals_left),
        "notes": notes,
    }


def monthly_history(end_month, months, category=None) -> dict:
    """Money in, money out and (optionally) one category's net spending for each
    of the ``months`` months up to ``end_month``, oldest first, with averages
    over the months that have any transactions.
    """
    end = end_month if isinstance(end_month, date) else parse_month(end_month)
    if end is None:
        raise ToolInputError(f"end_month must be written YYYY-MM, got {end_month!r}.")
    if months is None:
        months = 3
    if not isinstance(months, int) or isinstance(months, bool) or not 1 <= months <= MAX_HISTORY_MONTHS:
        raise ToolInputError(f"months must be a whole number from 1 to {MAX_HISTORY_MONTHS}.")
    cat = _category(category) if category else None

    starts = []
    current = end.replace(day=1)
    for _ in range(months):
        starts.append(current)
        current = (current - timedelta(days=1)).replace(day=1)
    starts.reverse()

    rows, outs, cat_spends = [], [], []
    for start in starts:
        first, last = month_bounds(start)
        money_in, money_out, count = _month_flow(first, last)
        row = {"month": start.strftime("%Y-%m"), "transaction_count": count,
               "money_in": rupees(money_in), "money_out": rupees(money_out)}
        if cat is not None:
            spent = net_spent_paise(cat.id, start)
            row["category_spent"] = rupees(spent)
        if count:
            outs.append(money_out)
            if cat is not None:
                cat_spends.append(spent)
        rows.append(row)

    average_out = _average_paise(outs)
    average_cat = _average_paise(cat_spends)
    return {
        "end_month": end.strftime("%Y-%m"),
        "category": cat.name if cat else None,
        "currency": "INR",
        "months": rows,
        "months_with_data": len(outs),
        "average_money_out": None if average_out is None else rupees(average_out),
        "average_category_spent": None if average_cat is None else rupees(average_cat),
        "note": "Averages count only months that have transactions.",
    }
