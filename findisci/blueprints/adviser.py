"""The adviser chat: ask a question about your money, get a planned, explained answer."""

from datetime import date

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ..agent.adviser import (VERDICT_LABELS, AdviserError, ask, default_as_of, save_answer,
                             tool_log_lines)
from ..extensions import db
from ..models import AdviserConversation
from ..owner import owned_or_404, owned_or_none

bp = Blueprint("adviser", __name__, url_prefix="/adviser")

EXAMPLES = [
    "Can I afford a ₹12,000 phone this month?",
    "Is this a normal month for eating out?",
    "What should I cut to keep all my rules this month?",
]


@bp.route("/")
def index():
    conversations = AdviserConversation.query.order_by(AdviserConversation.created_at.desc(),
                                                       AdviserConversation.id.desc()).all()
    selected = None
    if request.args.get("c"):
        selected = owned_or_none(AdviserConversation, request.args.get("c", type=int))
    return render_template(
        "adviser.html",
        conversations=conversations,
        selected=selected,
        default_as_of=default_as_of(),
        examples=EXAMPLES,
        verdict_labels=VERDICT_LABELS,
        tool_lines={t.id: tool_log_lines(t.tool_log or []) for t in (selected.turns if selected else [])},
    )


@bp.route("/ask", methods=["POST"])
def ask_question():
    conversation = None
    if request.form.get("conversation_id"):
        conversation = owned_or_404(AdviserConversation, request.form.get("conversation_id", type=int))
    back = url_for("adviser.index", c=conversation.id) if conversation else url_for("adviser.index")
    try:
        as_of = date.fromisoformat(request.form["as_of"]) if request.form.get("as_of") else default_as_of()
    except ValueError:
        flash("The 'as of' day must be a date.", "error")
        return redirect(back)
    try:
        answer = ask(request.form.get("question", ""),
                     earlier_turns=conversation.turns if conversation else (), as_of=as_of)
    except AdviserError as exc:
        flash(str(exc), "error")
        return redirect(back)
    turn = save_answer(answer, conversation)
    return redirect(url_for("adviser.index", c=turn.conversation_id, _anchor=f"turn-{turn.position}"))


@bp.route("/<int:conversation_id>/delete", methods=["POST"])
def delete(conversation_id):
    conversation = owned_or_404(AdviserConversation, conversation_id)
    db.session.delete(conversation)
    db.session.commit()
    flash("Conversation deleted.", "success")
    return redirect(url_for("adviser.index"))
