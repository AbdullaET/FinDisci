"""The Alembic migrations must build the same tables as the models, and give old records an owner."""

import pytest

from flask_migrate import upgrade
from sqlalchemy import inspect

from findisci import create_app
from findisci.extensions import db


def test_migrations_match_models(tmp_path):
    app = create_app({"TESTING": True, "SECRET_KEY": "test",
                      "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'migrated.db'}"})
    with app.app_context():
        upgrade()
        inspector = inspect(db.engine)
        tables = set(inspector.get_table_names()) - {"alembic_version"}
        assert tables == set(db.metadata.tables)
        for name, table in db.metadata.tables.items():
            columns = {c["name"] for c in inspector.get_columns(name)}
            assert columns == {c.name for c in table.columns}, name


# --- Giving existing records an owner ---------------------------------------------

BEFORE_OWNERS = "6a7cef787eef"  # the last revision where everyone shared one set of data


def _old_database(tmp_path, with_users=True):
    """A database as it was before owners, with a viewer made before the admin."""
    from flask_migrate import upgrade
    from sqlalchemy import text

    app = create_app({"TESTING": True, "SECRET_KEY": "test",
                      "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'old.db'}"})
    with app.app_context():
        upgrade(revision=BEFORE_OWNERS)
        with db.engine.begin() as con:
            if with_users:
                for uid, name, role in ((1, "priya", "viewer"), (2, "abdu", "admin")):
                    con.execute(text(
                        "INSERT INTO users (id, username, password_hash, role, active, session_token, "
                        "failed_logins, created_at, password_changed_at) VALUES "
                        "(:id, :name, 'x', :role, 1, :token, 0, '2026-12-28', '2026-12-28')"),
                        {"id": uid, "name": name, "role": role, "token": f"t{uid}"})
            con.execute(text("INSERT INTO categories (id, name) VALUES (1, 'Eating out')"))
            con.execute(text(
                "INSERT INTO transactions (id, date, description, merchant, amount_paise, direction, "
                "category_id, category_source, source, fingerprint, created_at) VALUES "
                "(1, '2026-11-02', 'UPI-SWIGGY', 'SWIGGY', 45000, 'debit', 1, 'keyword', 'statement', "
                "'fp1', '2026-12-28')"))
            con.execute(text("INSERT INTO goals (id, name, target_paise, saved_paise) VALUES (1, 'Laptop', 100, 0)"))
            con.execute(text(
                "INSERT INTO money_rules (id, name, category_id, monthly_limit_paise, created_at) "
                "VALUES (1, 'Eating out', 1, 400000, '2026-12-28')"))
            con.execute(text(
                "INSERT INTO nudges (id, created_at, kind, priority, dedupe_key, message, endpoint, "
                "endpoint_args) VALUES (1, '2026-12-28', 'rule_close', 20, 'rule:1:2026-11:close', "
                "'Close', 'dashboard.index', '{}')"))
    return app


def test_existing_records_go_to_the_first_admin(tmp_path):
    from flask_migrate import downgrade, upgrade
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    app = _old_database(tmp_path)
    with app.app_context():
        upgrade()
        with db.engine.connect() as con:
            for table in ("transactions", "goals", "money_rules", "nudges"):
                owners = {row[0] for row in con.execute(text(f"SELECT user_id FROM {table}"))}
                assert owners == {2}, table  # abdu, the admin, not priya who came first

        # Uniqueness is per user now: priya may have the same statement row, abdu may not have two.
        insert = text(
            "INSERT INTO transactions (date, description, merchant, amount_paise, direction, "
            "category_id, category_source, source, fingerprint, created_at, user_id) VALUES "
            "('2026-11-02', 'UPI-SWIGGY', 'SWIGGY', 45000, 'debit', 1, 'keyword', 'statement', "
            "'fp1', '2026-12-28', :user)")
        with db.engine.begin() as con:
            con.execute(insert, {"user": 1})
        with pytest.raises(IntegrityError):
            with db.engine.begin() as con:
                con.execute(insert, {"user": 2})

        # Going back refuses while two people share a row, rather than deleting one.
        with pytest.raises(SystemExit):  # Flask-Migrate logs the reason and exits
            downgrade(revision=BEFORE_OWNERS)
        with db.engine.connect() as con:
            assert con.execute(text("SELECT COUNT(*) FROM transactions")).scalar() == 2
        with db.engine.begin() as con:
            con.execute(text("DELETE FROM transactions WHERE user_id = 1"))
        downgrade(revision=BEFORE_OWNERS)
        upgrade()


def test_records_with_no_one_to_own_them_wait_for_assign_unowned(tmp_path):
    from flask_migrate import upgrade

    from findisci.models import Goal, Transaction, User
    from findisci.owner import acting_as

    app = _old_database(tmp_path, with_users=False)
    with app.app_context():
        upgrade()
        runner = app.test_cli_runner()
        made = runner.invoke(args=["create-user", "abdu", "--password", "first-pass-123"])
        assert "4 records from before sign-in have no owner" in made.output
        abdu = User.query.filter_by(username="abdu").one()
        with acting_as(abdu):
            assert Transaction.query.count() == 0  # nobody sees unowned records

        assert "Gave 4 records to abdu" in runner.invoke(args=["assign-unowned", "abdu"]).output
        assert "Every record already has an owner" in runner.invoke(args=["assign-unowned", "abdu"]).output
        assert "have no owner" not in runner.invoke(args=["setup"]).output
        with acting_as(abdu):
            assert Transaction.query.count() == 1 and Goal.query.one().name == "Laptop"
        assert "no user called ghost" in runner.invoke(args=["assign-unowned", "ghost"]).output
