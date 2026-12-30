"""Weekly reviews written by the agent, and your decision on each suggestion."""

from datetime import date

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ..agent.data import default_review_week, week_bounds
from ..agent.review import ReviewError, save_review, tool_log_summary, write_weekly_review
from ..extensions import db
from ..models import REVIEW_ACCEPTED, REVIEW_PENDING, REVIEW_REJECTED, WeeklyReview
from ..owner import owned_or_404

bp = Blueprint("reviews", __name__, url_prefix="/reviews")


@bp.route("/")
def index():
    reviews = WeeklyReview.query.order_by(WeeklyReview.week_start.desc(),
                                          WeeklyReview.created_at.desc()).all()
    return render_template(
        "reviews.html",
        reviews=reviews,
        default_week=default_review_week(),
        tool_lines={r.id: tool_log_summary(r.tool_log or []) for r in reviews},
    )


@bp.route("/write", methods=["POST"])
def write():
    try:
        day = date.fromisoformat(request.form.get("week", ""))
    except ValueError:
        flash("Pick a day in the week you want reviewed.", "error")
        return redirect(url_for("reviews.index"))
    monday, sunday = week_bounds(day)
    try:
        draft = write_weekly_review(monday)
    except ReviewError as exc:
        flash(str(exc), "error")
        return redirect(url_for("reviews.index"))
    save_review(draft)
    flash(f"Review written for {monday:%d %b} to {sunday:%d %b %Y}.", "success")
    return redirect(url_for("reviews.index"))


@bp.route("/<int:review_id>/decision", methods=["POST"])
def decide(review_id):
    review = owned_or_404(WeeklyReview, review_id)
    decision = request.form.get("decision")
    if decision not in (REVIEW_ACCEPTED, REVIEW_REJECTED, REVIEW_PENDING):
        flash("Choose accept or reject.", "error")
        return redirect(url_for("reviews.index"))
    review.suggestion_status = decision
    db.session.commit()
    if decision == REVIEW_ACCEPTED:
        flash("Suggestion accepted. FinDisci doesn't change rules by itself, so make the change "
              "on the Money rules page when you're ready.", "success")
    elif decision == REVIEW_REJECTED:
        flash("Suggestion rejected.", "success")
    return redirect(url_for("reviews.index"))
