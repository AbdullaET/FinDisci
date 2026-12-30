"""Transaction list, category fixes, quick add for cash and CSV export."""

import csv
import io
from datetime import date

from flask import Blueprint, Response, flash, redirect, render_template, request, url_for

from ..categorize import Categorizer, extract_merchant, set_category
from ..extensions import db
from ..models import CREDIT, DEBIT, SOURCE_MANUAL, Category, Transaction
from ..money import parse_rupees, to_paise
from ..nudges import check as check_nudges
from ..owner import owned_or_404
from ..periods import available_months, selected_month
from ..rules import month_bounds

bp = Blueprint("transactions", __name__, url_prefix="/transactions")


def _back(month=None):
    return redirect(url_for("transactions.index", month=month or request.form.get("month")))


@bp.route("/")
def index():
    month = selected_month(request.args.get("month"))
    first, last = month_bounds(month)
    query = Transaction.query.filter(Transaction.date >= first, Transaction.date <= last)
    category_id = request.args.get("category", type=int)
    if category_id:
        query = query.filter(Transaction.category_id == category_id)
    rows = query.order_by(Transaction.date.desc(), Transaction.id.desc()).all()
    return render_template(
        "transactions.html",
        month=month,
        months=available_months(),
        transactions=rows,
        categories=Category.query.order_by(Category.name).all(),
        category_id=category_id,
        today=date.today().isoformat(),
    )


@bp.route("/<int:txn_id>/category", methods=["POST"])
def change_category(txn_id):
    txn = owned_or_404(Transaction, txn_id)
    category = db.session.get(Category, request.form.get("category_id", type=int) or 0)
    if category is None:
        flash("Pick a category.", "error")
        return _back()
    changed = set_category(txn, category)
    db.session.commit()
    extra = f" and {changed} more from {txn.merchant}" if changed else ""
    flash(f"Set {category.name} for this transaction{extra}. "
          f"Future {txn.merchant} transactions will use it too.", "success")
    return _back()


@bp.route("/add", methods=["POST"])
def add():
    """Quick add, mainly for cash. Unlike v1, you choose the date."""
    description = request.form.get("description", "").strip()
    direction = request.form.get("direction", DEBIT)
    try:
        txn_date = date.fromisoformat(request.form.get("date", ""))
    except ValueError:
        flash("Enter a valid date.", "error")
        return _back()
    try:
        amount = parse_rupees(request.form.get("amount", ""))
    except ValueError:
        amount = 0
    if amount <= 0:
        flash("The amount must be more than zero.", "error")
        return _back()
    if not description:
        flash("Add a short description.", "error")
        return _back()
    if direction not in (DEBIT, CREDIT):
        direction = DEBIT

    merchant = extract_merchant(description)
    category = db.session.get(Category, request.form.get("category_id", type=int) or 0)
    source = SOURCE_MANUAL
    if category is None:
        category, source = Categorizer().categorize(description, merchant, direction)
    db.session.add(Transaction(
        date=txn_date, description=description, merchant=merchant,
        amount_paise=to_paise(amount), direction=direction, category=category,
        category_source=source, source="manual",
    ))
    db.session.commit()
    flash("Transaction added.", "success")
    check_nudges()
    return _back(txn_date.strftime("%Y-%m"))


@bp.route("/<int:txn_id>/delete", methods=["POST"])
def delete(txn_id):
    txn = owned_or_404(Transaction, txn_id)
    db.session.delete(txn)
    db.session.commit()
    flash("Transaction deleted.", "success")
    return _back()


@bp.route("/export")
def export():
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Date", "Description", "Merchant", "Direction", "Amount", "Category"])
    for t in Transaction.query.order_by(Transaction.date, Transaction.id):
        writer.writerow([t.date.isoformat(), t.description, t.merchant, t.direction,
                         f"{t.amount:.2f}", t.category.name])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=transactions.csv"})
