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


@pytest.fixture
def imported(app, sample_text):
    """The app with the synthetic November 2026 statement imported."""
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
