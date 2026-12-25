"""Dashboard: rule status for the month and where the money went."""

from datetime import date

from flask import Blueprint, render_template, request
from sqlalchemy import case, func

from ..extensions import db
from ..models import CREDIT, DEBIT, Category, Transaction
from ..money import from_paise
from ..nudges import open_nudges
from ..periods import available_months, selected_month
from ..rules import all_rule_statuses, month_bounds

bp = Blueprint("dashboard", __name__)


@bp.route("/")
def index():
    month = selected_month(request.args.get("month"))
    first, last = month_bounds(month)
    in_month = (Transaction.date >= first, Transaction.date <= last)

    def total(direction):
        paise = db.session.query(func.coalesce(func.sum(Transaction.amount_paise), 0)).filter(
            Transaction.direction == direction, *in_month).scalar()
        return from_paise(paise)

    # Same netting as the rules engine: refunds come off the category they land in.
    net = func.sum(case(
        (Transaction.direction == DEBIT, Transaction.amount_paise),
        else_=-Transaction.amount_paise,
    ))
    by_category = (
        db.session.query(Category.name, net)
        .join(Transaction.category)
        .filter(Category.name != "Income", *in_month)
        .group_by(Category.name)
        .having(net > 0)
        .order_by(net.desc())
        .all()
    )
    uncategorized = Transaction.query.join(Transaction.category).filter(
        Category.name == "Uncategorized", *in_month).count()

    return render_template(
        "dashboard.html",
        month=month,
        months=available_months(),
        statuses=all_rule_statuses(month, date.today()),
        money_out=total(DEBIT),
        money_in=total(CREDIT),
        by_category=[(name, from_paise(paise)) for name, paise in by_category],
        uncategorized=uncategorized,
        has_transactions=Transaction.query.count() > 0,
        nudge_items=open_nudges(limit=3),
    )
