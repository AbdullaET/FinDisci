"""Signing in and out, and your own account."""

from flask import (Blueprint, flash, redirect, render_template, request, session,
                   url_for)
from flask_login import current_user, login_user, logout_user
from werkzeug.security import check_password_hash

from ..auth import (AuthError, authenticate, no_users_yet, redirect_after_login,
                    safe_next_url, set_password)
from ..extensions import db

bp = Blueprint("auth", __name__)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect_after_login()

    error = None
    username = ""
    if request.method == "POST":
        username = request.form.get("username", "")
        result = authenticate(username, request.form.get("password", ""))
        if result.user is not None:
            next_url = safe_next_url(request.args.get("next"))
            # A fresh session on sign-in, so a session id planted before it is useless.
            session.clear()
            remember = request.form.get("remember") == "on"
            session.permanent = remember
            login_user(result.user)
            return redirect(next_url or url_for("dashboard.index"))
        error = result.error

    return render_template("auth/login.html", error=error, username=username,
                           next_url=safe_next_url(request.args.get("next")),
                           no_users=no_users_yet()), (401 if error else 200)


@bp.route("/logout", methods=["POST"])
def logout():
    logout_user()
    session.clear()
    flash("You're signed out.", "success")
    return redirect(url_for("auth.login"))


@bp.route("/account")
def account():
    return render_template("auth/account.html")


@bp.route("/account/password", methods=["POST"])
def change_password():
    user = current_user._get_current_object()
    if not check_password_hash(user.password_hash, request.form.get("current_password", "")):
        flash("Your current password isn't right.", "error")
        return redirect(url_for("auth.account"))
    new = request.form.get("new_password", "")
    if new != request.form.get("confirm_password", ""):
        flash("The two new passwords don't match.", "error")
        return redirect(url_for("auth.account"))
    try:
        set_password(user, new)
    except AuthError as exc:
        flash(str(exc), "error")
        return redirect(url_for("auth.account"))
    db.session.commit()
    # The new token signs out every other device; sign this one back in with it.
    login_user(user)
    flash("Password changed. Other devices have been signed out.", "success")
    return redirect(url_for("auth.account"))
