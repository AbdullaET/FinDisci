"""Managing who can sign in. Admins only."""

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ..auth import (AuthError, active_admin_count, admin_required, check_role, create_user,
                    rotate_session_token, set_password)
from ..extensions import db
from ..models import ROLE_ADMIN, ROLES, User

bp = Blueprint("users", __name__, url_prefix="/users")


@bp.before_request
@admin_required
def only_admins():
    return None


@bp.route("/")
def index():
    return render_template("users.html", users=User.query.order_by(User.username).all(),
                           roles=ROLES)


@bp.route("/add", methods=["POST"])
def add():
    password = request.form.get("password", "")
    if password != request.form.get("confirm_password", ""):
        flash("The two passwords don't match.", "error")
        return redirect(url_for("users.index"))
    try:
        user = create_user(request.form.get("username", ""), password,
                           request.form.get("role", ""))
    except AuthError as exc:
        flash(str(exc), "error")
        return redirect(url_for("users.index"))
    flash(f"Added {user.username} as {user.role}. Give them their password in person, "
          "and they can change it on their Account page.", "success")
    return redirect(url_for("users.index"))


def _would_leave_no_admin(user: User, new_role: str | None = None, deactivate: bool = False) -> bool:
    if user.role != ROLE_ADMIN or not user.active:
        return False
    losing_admin = deactivate or (new_role is not None and new_role != ROLE_ADMIN)
    return losing_admin and active_admin_count(excluding=user) == 0


@bp.route("/<int:user_id>/role", methods=["POST"])
def change_role(user_id):
    user = db.get_or_404(User, user_id)
    try:
        role = check_role(request.form.get("role", ""))
    except AuthError as exc:
        flash(str(exc), "error")
        return redirect(url_for("users.index"))
    if _would_leave_no_admin(user, new_role=role):
        flash("FinDisci needs at least one active admin. Make someone else an admin first.", "error")
        return redirect(url_for("users.index"))
    if role != user.role:
        user.role = role
        rotate_session_token(user)  # they sign in again with the new role
        db.session.commit()
        flash(f"{user.username} is now {role}.", "success")
    return redirect(url_for("users.index"))


@bp.route("/<int:user_id>/active", methods=["POST"])
def set_active(user_id):
    user = db.get_or_404(User, user_id)
    turn_on = request.form.get("active") == "on"
    if not turn_on:
        if user.id == current_user.id:
            flash("You can't switch off your own account.", "error")
            return redirect(url_for("users.index"))
        if _would_leave_no_admin(user, deactivate=True):
            flash("FinDisci needs at least one active admin.", "error")
            return redirect(url_for("users.index"))
    if bool(user.active) != turn_on:
        user.active = turn_on
        user.failed_logins = 0
        user.locked_until = None
        rotate_session_token(user)
        db.session.commit()
        flash(f"{user.username} can {'now' if turn_on else 'no longer'} sign in.", "success")
    return redirect(url_for("users.index"))


@bp.route("/<int:user_id>/password", methods=["POST"])
def reset_password(user_id):
    user = db.get_or_404(User, user_id)
    if user.id == current_user.id:
        flash("Change your own password on your Account page.", "error")
        return redirect(url_for("users.index"))
    password = request.form.get("password", "")
    if password != request.form.get("confirm_password", ""):
        flash("The two passwords don't match.", "error")
        return redirect(url_for("users.index"))
    try:
        set_password(user, password)
    except AuthError as exc:
        flash(str(exc), "error")
        return redirect(url_for("users.index"))
    db.session.commit()
    flash(f"New password set for {user.username}. They've been signed out everywhere.", "success")
    return redirect(url_for("users.index"))
