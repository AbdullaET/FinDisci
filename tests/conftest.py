from pathlib import Path

import pytest

from findisci import create_app
from findisci.extensions import db
from findisci.seed import seed_defaults

SAMPLE = Path(__file__).resolve().parent.parent / "samples" / "sample_statement.csv"


# Test-only passwords, never used outside the test database.
PASSWORDS = {"admin": "admin-pass-123", "editor": "editor-pass-123", "viewer": "viewer-pass-123"}


def make_app(tmp_path, **config):
    return create_app({
        "TESTING": True,
        "SECRET_KEY": "test",
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'test.db'}",
        # Most tests aren't about CSRF; tests/test_auth.py switches it on.
        "WTF_CSRF_ENABLED": False,
        "PASSWORD_HASH_METHOD": "scrypt:1024:8:1",  # cheap, so the suite stays quick
        **config,
    })


def _fresh_g_per_request(app):
    """Give each test request an empty ``g``, as a real server does.

    The fixtures keep one app context open for the whole test, and Flask reuses
    it for requests, so without this ``g`` (where Flask-Login keeps the signed-in
    user and Flask-WTF the CSRF token) would carry over from one request, or
    one browser, to the next.
    """
    from flask import g

    def clear():
        for name in list(g):
            g.pop(name)

    app.before_request_funcs.setdefault(None, []).insert(0, clear)


@pytest.fixture
def app(tmp_path):
    app = make_app(tmp_path)
    _fresh_g_per_request(app)
    with app.app_context():
        db.create_all()
        seed_defaults()
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture
def users(app):
    """One user for each role, named after it.

    Code the test runs outside a web request acts as the admin, so fixtures
    such as ``imported`` belong to the account ``client`` signs in with.
    """
    from findisci.auth import create_user
    from findisci.owner import acting_as

    made = {role: create_user(role, password, role) for role, password in PASSWORDS.items()}
    with acting_as(made["admin"]):
        yield made


@pytest.fixture
def owner(users):
    """The admin, whose data the fixtures below make."""
    return users["admin"]


def count_everyones(model) -> int:
    """Rows of ``model`` across every user, to check that nothing was written at all."""
    from findisci.owner import all_owners

    with all_owners():
        return model.query.count()


def sign_in(client, username, password=None):
    response = client.post("/login", data={"username": username,
                                           "password": password or PASSWORDS[username]})
    assert response.status_code == 302, response.get_data(as_text=True)
    return client


@pytest.fixture
def anon_client(app):
    """A browser that hasn't signed in."""
    return app.test_client()


@pytest.fixture
def client(app, users):
    """A browser signed in as an admin, which can reach every page."""
    return sign_in(app.test_client(), "admin")


@pytest.fixture
def viewer_client(app, users):
    return sign_in(app.test_client(), "viewer")


@pytest.fixture
def editor_client(app, users):
    return sign_in(app.test_client(), "editor")


@pytest.fixture
def sample_text():
    return SAMPLE.read_text(encoding="utf-8")


@pytest.fixture
def imported(app, owner, sample_text):
    """The app with the synthetic November 2026 statement imported, owned by the admin."""
    from findisci.ingest.service import import_statement_text

    import_statement_text(sample_text, "sample_statement.csv")
    return app


@pytest.fixture
def eating_out_rule(imported):
    """Eating out up to ₹4,000 a month, which the sample month breaks."""
    from findisci.models import Category, MoneyRule

    rule = MoneyRule(name="Eating out up to ₹4,000 a month",
                     category=Category.query.filter_by(name="Eating out").one(),
                     monthly_limit_paise=400000)
    db.session.add(rule)
    db.session.commit()
    return rule
