"""Savings goals, carried over from v1."""

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ..extensions import db
from ..models import Goal
from ..money import parse_rupees, to_paise
from ..owner import owned_or_404

bp = Blueprint("goals", __name__, url_prefix="/goals")


@bp.route("/")
def index():
    return render_template("goals.html", goals=Goal.query.order_by(Goal.id).all())


@bp.route("/add", methods=["POST"])
def add():
    name = request.form.get("name", "").strip()
    try:
        target = parse_rupees(request.form.get("target", ""))
        if target <= 0:
            raise ValueError
    except ValueError:
        flash("The target must be an amount above zero.", "error")
        return redirect(url_for("goals.index"))
    if not name:
        flash("Give the goal a name.", "error")
        return redirect(url_for("goals.index"))
    db.session.add(Goal(name=name, target_paise=to_paise(target), saved_paise=0))
    db.session.commit()
    flash("Goal added.", "success")
    return redirect(url_for("goals.index"))


@bp.route("/<int:goal_id>/save", methods=["POST"])
def save(goal_id):
    goal = owned_or_404(Goal, goal_id)
    try:
        amount = parse_rupees(request.form.get("amount", ""))
    except ValueError:
        flash("Enter a valid amount.", "error")
        return redirect(url_for("goals.index"))
    goal.saved_paise = max(goal.saved_paise + to_paise(amount), 0)
    db.session.commit()
    flash("Goal updated.", "success")
    return redirect(url_for("goals.index"))


@bp.route("/<int:goal_id>/delete", methods=["POST"])
def delete(goal_id):
    goal = owned_or_404(Goal, goal_id)
    db.session.delete(goal)
    db.session.commit()
    flash("Goal deleted.", "success")
    return redirect(url_for("goals.index"))
