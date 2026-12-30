"""Money rules. Milestone 1 supports a monthly spending limit on a category."""

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ..extensions import db
from ..models import Category, MoneyRule
from ..money import parse_rupees, to_paise
from ..owner import owned_or_404

bp = Blueprint("rules", __name__, url_prefix="/rules")


@bp.route("/")
def index():
    return render_template(
        "rules.html",
        rules=MoneyRule.query.order_by(MoneyRule.id).all(),
        categories=Category.query.order_by(Category.name).all(),
    )


@bp.route("/add", methods=["POST"])
def add():
    category = db.session.get(Category, request.form.get("category_id", type=int) or 0)
    try:
        limit = parse_rupees(request.form.get("limit", ""))
        if limit <= 0:
            raise ValueError
    except ValueError:
        flash("The monthly limit must be an amount above zero.", "error")
        return redirect(url_for("rules.index"))
    if category is None:
        flash("Pick the category this rule covers.", "error")
        return redirect(url_for("rules.index"))
    name = request.form.get("name", "").strip() or f"{category.name} up to ₹{limit:,.0f} a month"
    db.session.add(MoneyRule(name=name, category=category, monthly_limit_paise=to_paise(limit)))
    db.session.commit()
    flash(f"Rule added: {name}.", "success")
    return redirect(url_for("dashboard.index"))


@bp.route("/<int:rule_id>/edit", methods=["POST"])
def edit(rule_id):
    rule = owned_or_404(MoneyRule, rule_id)
    try:
        limit = parse_rupees(request.form.get("limit", ""))
        if limit <= 0:
            raise ValueError
    except ValueError:
        flash("The monthly limit must be an amount above zero.", "error")
        return redirect(url_for("rules.index"))
    rule.monthly_limit_paise = to_paise(limit)
    name = request.form.get("name", "").strip()
    if name:
        rule.name = name
    db.session.commit()
    flash("Rule updated.", "success")
    return redirect(url_for("rules.index"))


@bp.route("/<int:rule_id>/delete", methods=["POST"])
def delete(rule_id):
    rule = owned_or_404(MoneyRule, rule_id)
    db.session.delete(rule)
    db.session.commit()
    flash("Rule deleted.", "success")
    return redirect(url_for("rules.index"))
