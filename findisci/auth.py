"""Who is signed in, and what they may do.

Authentication (who are you?):

- Passwords are hashed with scrypt and a random salt (``werkzeug.security``).
  FinDisci never stores or logs a password.
- Flask-Login keeps the signed-in person in Flask's signed session cookie. The
  cookie holds the user's ``session_token``, not their id, so a new password,
  a role change or deactivation signs them out on every device.
- Five wrong passwords in a row lock that account for 15 minutes.
- Every POST form carries a CSRF token (Flask-WTF); a POST without a valid one
  is refused with 400.

Authorisation (what may you do?) is deny-by-default and lives in one place,
``guard_request`` below, so a new page is protected without anyone remembering
to add a decorator:

- Every endpoint needs a signed-in, active user, except the sign-in page and
  static files.
- Viewers may only read (GET/HEAD). Anything that changes data needs an editor
  or admin.
- The Users pages, and changes to the shared categories and keyword rules, are
  admin-only (``admin_required``).

Whose data a signed-in person sees is decided separately, in ``owner.py``:
everyone, admins included, sees and changes only their own money data.

The command line (``flask ...``), scheduled runs and the MCP server don't go
through HTTP, so none of this applies to them: whoever can run commands on the
computer can already read the database file. They say whose data they work
on with ``--user`` (see ``owner.acting_as``).
"""

import secrets
from datetime import datetime, timedelta, timezone
from functools import wraps
from urllib.parse import urlsplit

from flask import abort, current_app, redirect, render_template, request, url_for
from flask_login import LoginManager, current_user
from flask_wtf.csrf import CSRFProtect
from werkzeug.security import check_password_hash, generate_password_hash

from .extensions import db
from .models import ROLE_ADMIN, ROLES, User

login_manager = LoginManager()
csrf = CSRFProtect()

MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 256  # scrypt on huge input is slow; nobody types more
MAX_FAILED_LOGINS = 5
LOCK_MINUTES = 15
USERNAME_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789._-")

# Reachable without signing in.
PUBLIC_ENDPOINTS = {"auth.login", "static"}
# Changes a viewer may still make: their own sign-out and password.
VIEWER_WRITE_ENDPOINTS = {"auth.logout", "auth.change_password"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

# Checked against when the username doesn't exist, so a wrong username takes as
# long as a wrong password and the timing doesn't reveal which names exist.
_DUMMY_HASH = generate_password_hash(secrets.token_hex(16))


class AuthError(ValueError):
    """A problem with a username, password or role, worded for the person."""


def _utcnow():
    return datetime.now(timezone.utc)


def _as_utc(value):
    """SQLite gives back naive datetimes; they were written in UTC."""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


# --- Users ----------------------------------------------------------------


def normalize_username(username: str) -> str:
    name = (username or "").strip().lower()
    if not 3 <= len(name) <= 64 or not set(name) <= USERNAME_CHARS:
        raise AuthError("Usernames are 3 to 64 characters: letters, digits, dots, dashes "
                        "and underscores.")
    return name


def check_password_rules(password: str) -> None:
    if len(password or "") < MIN_PASSWORD_LENGTH:
        raise AuthError(f"Passwords need at least {MIN_PASSWORD_LENGTH} characters.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise AuthError(f"Passwords can be at most {MAX_PASSWORD_LENGTH} characters.")


def check_role(role: str) -> str:
    if role not in ROLES:
        raise AuthError("The role must be admin, editor or viewer.")
    return role


def set_password(user: User, password: str) -> None:
    """Hash and store a new password and sign the user out everywhere else."""
    check_password_rules(password)
    # scrypt with werkzeug's default cost. Tests set a cheaper scrypt cost to run fast.
    method = current_app.config.get("PASSWORD_HASH_METHOD", "scrypt")
    user.password_hash = generate_password_hash(password, method=method)
    user.password_changed_at = _utcnow()
    user.failed_logins = 0
    user.locked_until = None
    rotate_session_token(user)


def rotate_session_token(user: User) -> None:
    user.session_token = secrets.token_urlsafe(32)


def create_user(username: str, password: str, role: str = ROLE_ADMIN) -> User:
    name = normalize_username(username)
    check_role(role)
    if User.query.filter_by(username=name).first():
        raise AuthError(f"There is already a user called {name}.")
    user = User(username=name, role=role, active=True)
    set_password(user, password)
    db.session.add(user)
    db.session.commit()
    return user


def active_admin_count(excluding: User | None = None) -> int:
    query = User.query.filter_by(role=ROLE_ADMIN, active=True)
    if excluding is not None:
        query = query.filter(User.id != excluding.id)
    return query.count()


# --- Signing in -------------------------------------------------------------


class LoginResult:
    def __init__(self, user=None, error=None):
        self.user = user
        self.error = error


BAD_LOGIN = "That username and password don't match."


def authenticate(username: str, password: str) -> LoginResult:
    """Check a username and password. Counts failures and locks after too many."""
    name = (username or "").strip().lower()
    password = password or ""
    user = User.query.filter_by(username=name).first() if name else None
    if user is None or len(password) > MAX_PASSWORD_LENGTH:
        check_password_hash(_DUMMY_HASH, password[:MAX_PASSWORD_LENGTH])
        return LoginResult(error=BAD_LOGIN)

    now = _utcnow()
    locked_until = _as_utc(user.locked_until)
    if locked_until and locked_until > now:
        check_password_hash(_DUMMY_HASH, password)
        minutes = max(1, int((locked_until - now).total_seconds() // 60) + 1)
        return LoginResult(error=f"Too many wrong passwords. Try again in {minutes} "
                                 f"minute{'s' if minutes != 1 else ''}.")

    if not check_password_hash(user.password_hash, password):
        user.failed_logins = (user.failed_logins or 0) + 1
        if user.failed_logins >= MAX_FAILED_LOGINS:
            user.locked_until = now + timedelta(minutes=LOCK_MINUTES)
            user.failed_logins = 0
        db.session.commit()
        return LoginResult(error=BAD_LOGIN)

    if not user.active:
        # Only said once the password is right, so it doesn't reveal accounts.
        return LoginResult(error="This account is switched off. Ask an admin to turn it back on.")

    user.failed_logins = 0
    user.locked_until = None
    user.last_login_at = now
    db.session.commit()
    return LoginResult(user=user)


def safe_next_url(target: str | None) -> str | None:
    """Only follow ``next`` to a path on this site, never to another host."""
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return None
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return None
    return target


# --- Authorisation --------------------------------------------------------


@login_manager.user_loader
def load_user(token: str):
    if not token:
        return None
    return User.query.filter_by(session_token=token, active=True).first()


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user.is_authenticated:
            return login_manager.unauthorized()
        if not current_user.is_admin:
            abort(403)
        return view(*args, **kwargs)

    return wrapped


def guard_request():
    """Runs before every request: sign-in first, then role."""
    endpoint = request.endpoint
    if endpoint is None:  # 404s: let Flask answer them
        return None
    if endpoint in PUBLIC_ENDPOINTS:
        return None
    if not current_user.is_authenticated:
        if request.method not in SAFE_METHODS:
            # Don't come back to a form action after signing in: it only takes POST.
            return redirect(url_for("auth.login"))
        return login_manager.unauthorized()
    if request.method not in SAFE_METHODS and not current_user.can_edit \
            and endpoint not in VIEWER_WRITE_ENDPOINTS:
        abort(403)
    return None


def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    if request.endpoint != "static":
        # Money data shouldn't stay in the browser cache, where the back button
        # could show it after signing out.
        response.headers["Cache-Control"] = "no-store"
    return response


def forbidden(_error):
    return render_template("errors/403.html"), 403


def csrf_failed(_error):
    return render_template("errors/csrf.html"), 400


def init_app(app):
    # Flask fills these keys with its own defaults, so setdefault wouldn't work.
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    if not app.config.get("SESSION_COOKIE_SAMESITE"):
        app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=14)  # "Keep me signed in"
    app.config.setdefault("WTF_CSRF_TIME_LIMIT", None)  # a token lasts as long as the session

    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Sign in to see your money."
    login_manager.login_message_category = "error"
    csrf.init_app(app)

    app.before_request(guard_request)
    app.after_request(add_security_headers)
    app.register_error_handler(403, forbidden)

    from flask_wtf.csrf import CSRFError

    app.register_error_handler(CSRFError, csrf_failed)

    @app.context_processor
    def auth_context():
        return {"current_user": current_user}

    return app


def no_users_yet() -> bool:
    try:
        return User.query.first() is None
    except Exception:  # noqa: BLE001 - before `flask setup` has made the tables
        db.session.rollback()
        return True


def redirect_after_login():
    return redirect(safe_next_url(request.args.get("next")) or url_for("dashboard.index"))
