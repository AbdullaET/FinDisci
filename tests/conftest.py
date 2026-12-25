from pathlib import Path

import pytest

from findisci import create_app
from findisci.extensions import db
from findisci.seed import seed_defaults

SAMPLE = Path(__file__).resolve().parent.parent / "samples" / "sample_statement.csv"


@pytest.fixture
def app(tmp_path):
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "test",
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'test.db'}",
    })
    with app.app_context():
        db.create_all()
        seed_defaults()
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def sample_text():
    return SAMPLE.read_text(encoding="utf-8")
