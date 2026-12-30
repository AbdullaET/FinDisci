"""Categories and the keyword rules that fill them.

Categories and keyword rules are one list shared by everyone (a keyword changes
how everyone's next import is sorted), so only admins change them. Merchant
fixes belong to the person who made them, like the rest of their money data.
"""

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ..auth import admin_required
from ..categorize import get_or_create_category
from ..extensions import db
from ..models import Category, CategoryKeyword, MerchantCategory
from ..owner import owned_or_404

bp = Blueprint("categories", __name__, url_prefix="/categories")


@bp.route("/")
def index():
    return render_template(
        "categories.html",
        categories=Category.query.order_by(Category.name).all(),
        merchants=MerchantCategory.query.order_by(MerchantCategory.merchant).all(),
    )


@bp.route("/add", methods=["POST"])
@admin_required
def add_category():
    name = request.form.get("name", "").strip()
    if not name:
        flash("Give the category a name.", "error")
    else:
        get_or_create_category(name)
        db.session.commit()
        flash(f"Category {name} is ready.", "success")
    return redirect(url_for("categories.index"))


@bp.route("/keywords/add", methods=["POST"])
@admin_required
def add_keyword():
    keyword = " ".join(request.form.get("keyword", "").upper().split())
    category = db.session.get(Category, request.form.get("category_id", type=int) or 0)
    if not keyword or category is None:
        flash("Enter a keyword and pick a category.", "error")
        return redirect(url_for("categories.index"))
    existing = CategoryKeyword.query.filter_by(keyword=keyword).first()
    if existing:
        existing.category = category
    else:
        db.session.add(CategoryKeyword(keyword=keyword, category=category))
    db.session.commit()
    flash(f"{keyword} now means {category.name} for new imports.", "success")
    return redirect(url_for("categories.index"))


@bp.route("/keywords/<int:keyword_id>/delete", methods=["POST"])
@admin_required
def delete_keyword(keyword_id):
    keyword = db.get_or_404(CategoryKeyword, keyword_id)
    db.session.delete(keyword)
    db.session.commit()
    flash("Keyword removed.", "success")
    return redirect(url_for("categories.index"))


@bp.route("/merchants/<int:merchant_id>/delete", methods=["POST"])
def forget_merchant(merchant_id):
    rule = owned_or_404(MerchantCategory, merchant_id)
    db.session.delete(rule)
    db.session.commit()
    flash(f"Forgot the category for {rule.merchant}.", "success")
    return redirect(url_for("categories.index"))
