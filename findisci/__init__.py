"""FinDisci — a personal money-rules tracker.

Run with ``flask --app findisci run`` (see README.md).
"""

import os
import secrets

from flask import Flask

from .extensions import db, migrate
from .money import format_inr


def _load_secret_key(instance_path: str) -> str:
    """Use FINDISCI_SECRET_KEY, else a key kept in the instance folder.

    v1 made a new key on every start, which logged everyone out and dropped
    flash messages after a restart.
    """
    from_env = os.environ.get("FINDISCI_SECRET_KEY")
    if from_env:
        return from_env
    path = os.path.join(instance_path, "secret_key")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    key = secrets.token_hex(32)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(key)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return key


def _localtime(value, fmt="%d %b %Y, %H:%M"):
    """Show a naive-UTC time from the database in this computer's local time."""
    if value is None:
        return ""
    from datetime import timezone

    return value.replace(tzinfo=timezone.utc).astimezone().strftime(fmt)


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__, instance_relative_config=True)
    os.makedirs(app.instance_path, exist_ok=True)

    app.config.from_mapping(
        SQLALCHEMY_DATABASE_URI=os.environ.get(
            "DATABASE_URL",
            "sqlite:///" + os.path.join(app.instance_path, "findisci.db"),
        ),
        MAX_CONTENT_LENGTH=5 * 1024 * 1024,  # statement uploads up to 5 MB
    )
    if os.environ.get("FINDISCI_SECURE_COOKIES", "").lower() in ("1", "true", "yes"):
        # Set this when FinDisci is served over HTTPS, so the sign-in cookie never
        # travels over plain HTTP.
        app.config["SESSION_COOKIE_SECURE"] = True
    if test_config:
        app.config.update(test_config)
    if not app.config.get("SECRET_KEY"):
        app.config["SECRET_KEY"] = _load_secret_key(app.instance_path)

    db.init_app(app)
    migrate.init_app(app, db, directory=os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "migrations")))

    app.jinja_env.filters["inr"] = format_inr

    from . import auth

    auth.init_app(app)

    from .blueprints import (adviser, categories, cooling_off, dashboard, goals, importer, nudges,
                             reviews, rules, transactions, users)
    from .blueprints import auth as auth_pages

    for module in (auth_pages, dashboard, transactions, importer, rules, reviews, adviser, nudges,
                   cooling_off, categories, goals, users):
        app.register_blueprint(module.bp)

    app.jinja_env.filters["localtime"] = _localtime

    @app.context_processor
    def nudge_count():
        from flask_login import current_user

        from .models import Nudge

        if not current_user.is_authenticated:
            return {"open_nudge_count": 0}
        try:
            return {"open_nudge_count": Nudge.query.filter(Nudge.dismissed_at.is_(None)).count()}
        except Exception:  # noqa: BLE001 - e.g. before `flask setup` has made the tables
            db.session.rollback()
            return {"open_nudge_count": 0}

    from .cli import register_cli

    register_cli(app)
    return app
