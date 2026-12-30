"""The cooling-off list: planned purchases that wait a set time before you buy."""

from datetime import timedelta

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ..extensions import db
from ..models import (PURCHASE_BOUGHT, PURCHASE_DROPPED, PURCHASE_WAITING, Category,
                      PlannedPurchase, utc_naive)
from ..money import format_inr, parse_rupees, to_paise
from ..owner import owned_or_404

bp = Blueprint("cooling_off", __name__, url_prefix="/cooling-off")

WAIT_CHOICES = [(24, "1 day"), (48, "2 days"), (72, "3 days"), (168, "1 week"), (720, "30 days")]
DEFAULT_WAIT_HOURS = 48


@bp.route("/")
def index():
    now = utc_naive()
    waiting = (PlannedPurchase.query.filter_by(status=PURCHASE_WAITING)
               .order_by(PlannedPurchase.ready_at).all())
    decided = (PlannedPurchase.query.filter(PlannedPurchase.status != PURCHASE_WAITING)
               .order_by(PlannedPurchase.decided_at.desc()).limit(20).all())
    return render_template(
        "cooling_off.html", now=now, waiting=waiting, decided=decided,
        categories=Category.query.order_by(Category.name).all(),
        wait_choices=WAIT_CHOICES, default_wait=DEFAULT_WAIT_HOURS,
    )


@bp.route("/add", methods=["POST"])
def add():
    name = request.form.get("name", "").strip()
    try:
        amount = parse_rupees(request.form.get("amount", ""))
        if amount <= 0:
            raise ValueError
    except ValueError:
        flash("The amount must be more than zero.", "error")
        return redirect(url_for("cooling_off.index"))
    if not name:
        flash("Say what you want to buy.", "error")
        return redirect(url_for("cooling_off.index"))
    wait = request.form.get("wait_hours", type=int) or DEFAULT_WAIT_HOURS
    if wait not in {hours for hours, _ in WAIT_CHOICES}:
        wait = DEFAULT_WAIT_HOURS
    category = db.session.get(Category, request.form.get("category_id", type=int) or 0)
    added = utc_naive()
    db.session.add(PlannedPurchase(
        name=name[:128], amount_paise=to_paise(amount), category=category,
        note=(request.form.get("note", "").strip() or None), added_at=added,
        wait_hours=wait, ready_at=added + timedelta(hours=wait),
    ))
    db.session.commit()
    flash(f"{name} is on the list. FinDisci will nudge you when the wait is over.", "success")
    return redirect(url_for("cooling_off.index"))


@bp.route("/<int:item_id>/decide", methods=["POST"])
def decide(item_id):
    item = owned_or_404(PlannedPurchase, item_id)
    decision = request.form.get("decision")
    if decision not in (PURCHASE_BOUGHT, PURCHASE_DROPPED, PURCHASE_WAITING):
        flash("Choose bought or dropped.", "error")
        return redirect(url_for("cooling_off.index"))
    item.status = decision
    item.decided_at = None if decision == PURCHASE_WAITING else utc_naive()
    db.session.commit()
    if decision == PURCHASE_DROPPED:
        flash(f"Dropped {item.name}. That's {format_inr(item.amount)} you kept.", "success")
    elif decision == PURCHASE_BOUGHT:
        flash(f"Marked {item.name} as bought. It will show up with your next statement.", "success")
    return redirect(url_for("cooling_off.index"))
