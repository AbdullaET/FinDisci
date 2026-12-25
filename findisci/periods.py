"""Month selection shared by the pages."""

from datetime import date, datetime

from sqlalchemy import func

from .extensions import db
from .models import Transaction


def parse_month(value: str | None):
    """'2026-11' -> date(2026, 11, 1); None if missing or malformed."""
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m").date()
    except ValueError:
        return None


def available_months():
    """Months that have transactions, newest first, as dates on the 1st."""
    rows = db.session.query(func.strftime("%Y-%m", Transaction.date)).distinct().all()
    months = sorted({parse_month(value) for (value,) in rows if value}, reverse=True)
    return [m for m in months if m]


def selected_month(value: str | None, today: date | None = None):
    """The month asked for, else the newest month with data, else this month.

    Defaulting to the newest month with data means a freshly imported statement
    for last month shows up straight away.
    """
    month = parse_month(value)
    if month:
        return month
    months = available_months()
    if months:
        return months[0]
    return (today or date.today()).replace(day=1)
