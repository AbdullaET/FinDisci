"""The data every adviser question is asked about.

A throwaway database in a temporary folder, never your own ``instance/``
database: the synthetic November 2026 statement from ``samples/``, plus a few
things a real person would have set up around it.

- Rules: Eating out up to ₹4,000, Groceries up to ₹3,000 and Shopping up to
  ₹2,000 a month. By 22 November Eating out is close, Groceries on track and
  Shopping broken; by the end of the month Eating out is broken too.
- Cooling-off list: headphones whose wait is over, and running shoes still
  waiting.
- A savings goal: an emergency fund of ₹1,00,000 with ₹40,000 saved.

The cooling-off tool decides whether a wait is over from the real clock, not
from the adviser's "today", so the shoes' wait is set to end 30 days after
whenever the eval runs. That keeps the answer the same next month and next year.
"""

import contextlib
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SAMPLE = REPO / "samples" / "sample_statement.csv"

RULES = [
    ("Eating out up to ₹4,000 a month", "Eating out", 4_000_00),
    ("Groceries up to ₹3,000 a month", "Groceries", 3_000_00),
    ("Shopping up to ₹2,000 a month", "Shopping", 2_000_00),
]

HEADPHONES = "Noise-cancelling headphones"
SHOES = "Running shoes"


def build_scenario(now: datetime | None = None) -> None:
    """Fill the current app's empty database with the eval scenario.

    Call it inside an app context whose database tables exist.
    """
    from findisci.extensions import db
    from findisci.ingest.service import import_statement_text
    from findisci.models import Category, Goal, MoneyRule, PlannedPurchase, utc_naive
    from findisci.seed import seed_defaults

    seed_defaults()
    import_statement_text(SAMPLE.read_text(encoding="utf-8"), SAMPLE.name)

    def category(name):
        return Category.query.filter_by(name=name).one()

    for name, category_name, limit_paise in RULES:
        db.session.add(MoneyRule(name=name, category=category(category_name),
                                 monthly_limit_paise=limit_paise))

    # Added on 19 November with a three-day wait: over by the 22nd, and ever since.
    added = datetime(2026, 11, 19, 9, 0)
    db.session.add(PlannedPurchase(
        name=HEADPHONES, amount_paise=8_999_00, category=category("Shopping"),
        added_at=added, wait_hours=72, ready_at=added + timedelta(hours=72)))

    # Added on 21 November; its wait ends 30 days after the eval runs.
    added = datetime(2026, 11, 21, 9, 0)
    ready = max(utc_naive(now), datetime(2026, 12, 31)) + timedelta(days=30)
    wait_hours = int((ready - added).total_seconds() // 3600) + 1
    db.session.add(PlannedPurchase(
        name=SHOES, amount_paise=4_500_00, category=category("Shopping"),
        added_at=added, wait_hours=wait_hours, ready_at=added + timedelta(hours=wait_hours)))

    db.session.add(Goal(name="Emergency fund", target_paise=1_00_000_00, saved_paise=40_000_00))
    db.session.commit()


@contextlib.contextmanager
def scenario_app(folder: str | Path | None = None, now: datetime | None = None):
    """An app context on a fresh database holding the scenario.

    With no ``folder``, the database lives in a temporary folder that is
    deleted afterwards.
    """
    from findisci import create_app
    from findisci.extensions import db

    with contextlib.ExitStack() as stack:
        if folder is None:
            folder = stack.enter_context(tempfile.TemporaryDirectory(prefix="findisci-eval-"))
        app = create_app({
            "TESTING": True,
            "SECRET_KEY": "adviser-eval",
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{Path(folder) / 'adviser_eval.db'}",
        })
        with app.app_context():
            db.create_all()
            build_scenario(now)
            try:
                yield app
            finally:
                db.session.remove()
                db.engine.dispose()
