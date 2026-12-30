"""Nudges FinDisci decided to tell you, and what the scheduler has been doing."""

from flask import Blueprint, flash, redirect, render_template, request, url_for

from .. import nudges as speaker
from ..extensions import db
from ..models import JobRun, Nudge, utc_naive
from ..owner import owned_or_404

bp = Blueprint("nudges", __name__, url_prefix="/nudges")


def _back():
    target = request.form.get("next")
    if target and target.startswith("/") and not target.startswith("//"):
        return redirect(target)
    return redirect(url_for("nudges.index"))


@bp.route("/")
def index():
    return render_template(
        "nudges.html",
        open_items=speaker.open_nudges(),
        dismissed=(Nudge.query.filter(Nudge.dismissed_at.isnot(None))
                   .order_by(Nudge.dismissed_at.desc()).limit(20).all()),
        runs=JobRun.query.order_by(JobRun.started_at.desc()).limit(20).all(),
        cap=speaker.MAX_NUDGES_PER_DAY,
    )


@bp.route("/check", methods=["POST"])
def check():
    result = speaker.check()
    if result.created:
        flash(f"{len(result.created)} new nudge{'s' if len(result.created) != 1 else ''}.", "success")
    else:
        flash("Nothing new worth a nudge.", "success")
    if result.held:
        flash(f"{result.held} more will wait until tomorrow, to keep to {speaker.MAX_NUDGES_PER_DAY} a day.",
              "success")
    return redirect(url_for("nudges.index"))


@bp.route("/<int:nudge_id>/dismiss", methods=["POST"])
def dismiss(nudge_id):
    speaker.dismiss(owned_or_404(Nudge, nudge_id))
    db.session.commit()
    return _back()


@bp.route("/dismiss-all", methods=["POST"])
def dismiss_all():
    Nudge.query.filter(Nudge.dismissed_at.is_(None)).update(
        {Nudge.dismissed_at: utc_naive()}, synchronize_session=False)
    db.session.commit()
    return _back()
