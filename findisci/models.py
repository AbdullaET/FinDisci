"""Database models for FinDisci v2.

Money columns hold whole paise (``*_paise`` integers). Use the ``amount``-style
properties to read them as ``Decimal`` rupees.
"""

from datetime import datetime, timezone

from .extensions import db
from .money import from_paise

DEBIT = "debit"
CREDIT = "credit"

# Where a transaction's category came from, shown in the UI.
SOURCE_MANUAL = "manual"      # you picked it for this transaction
SOURCE_MERCHANT = "merchant"  # you picked it earlier for this merchant
SOURCE_KEYWORD = "keyword"    # a keyword rule matched the description
SOURCE_DEFAULT = "default"    # nothing matched


def _utcnow():
    return datetime.now(timezone.utc)


class Category(db.Model):
    __tablename__ = "categories"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(64), unique=True, nullable=False)

    keywords = db.relationship(
        "CategoryKeyword", back_populates="category", cascade="all, delete-orphan"
    )

    def __repr__(self):
        return f"<Category {self.name}>"


class CategoryKeyword(db.Model):
    """A word that, found in a transaction description, sets its category."""

    __tablename__ = "category_keywords"

    id = db.Column(db.Integer, primary_key=True)
    keyword = db.Column(db.String(64), unique=True, nullable=False)  # stored upper-case
    category_id = db.Column(db.Integer, db.ForeignKey("categories.id"), nullable=False)

    category = db.relationship("Category", back_populates="keywords")


class MerchantCategory(db.Model):
    """Your correction for a merchant. It wins over keyword rules."""

    __tablename__ = "merchant_categories"

    id = db.Column(db.Integer, primary_key=True)
    merchant = db.Column(db.String(128), unique=True, nullable=False)
    category_id = db.Column(db.Integer, db.ForeignKey("categories.id"), nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)

    category = db.relationship("Category")


class ImportBatch(db.Model):
    """One statement file (or v1 database) imported at one time."""

    __tablename__ = "import_batches"

    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(255), nullable=False)
    imported_at = db.Column(db.DateTime(timezone=True), default=_utcnow, nullable=False)
    added = db.Column(db.Integer, default=0, nullable=False)
    duplicates = db.Column(db.Integer, default=0, nullable=False)
    skipped_lines = db.Column(db.Integer, default=0, nullable=False)


class Transaction(db.Model):
    __tablename__ = "transactions"

    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.Date, nullable=False, index=True)
    description = db.Column(db.String(512), nullable=False)
    merchant = db.Column(db.String(128), nullable=False, index=True)
    amount_paise = db.Column(db.Integer, nullable=False)  # always positive
    direction = db.Column(db.String(6), nullable=False)  # debit or credit
    category_id = db.Column(db.Integer, db.ForeignKey("categories.id"), nullable=False)
    category_source = db.Column(db.String(16), nullable=False, default=SOURCE_DEFAULT)
    source = db.Column(db.String(16), nullable=False)  # statement, manual, v1
    fingerprint = db.Column(db.String(64), unique=True, nullable=True)
    import_batch_id = db.Column(db.Integer, db.ForeignKey("import_batches.id"), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=_utcnow, nullable=False)

    category = db.relationship("Category")
    import_batch = db.relationship("ImportBatch")

    __table_args__ = (
        db.CheckConstraint("amount_paise > 0", name="ck_transactions_amount_positive"),
        db.CheckConstraint("direction IN ('debit', 'credit')", name="ck_transactions_direction"),
    )

    @property
    def amount(self):
        return from_paise(self.amount_paise)


class MoneyRule(db.Model):
    """A money promise. Milestone 1 has one kind: a monthly limit on a category."""

    __tablename__ = "money_rules"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(128), nullable=False)
    category_id = db.Column(db.Integer, db.ForeignKey("categories.id"), nullable=False)
    monthly_limit_paise = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=_utcnow, nullable=False)

    category = db.relationship("Category")

    __table_args__ = (
        db.CheckConstraint("monthly_limit_paise > 0", name="ck_money_rules_limit_positive"),
    )

    @property
    def monthly_limit(self):
        return from_paise(self.monthly_limit_paise)


class Goal(db.Model):
    """Savings goal, carried over from v1."""

    __tablename__ = "goals"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(128), nullable=False)
    target_paise = db.Column(db.Integer, nullable=False)
    saved_paise = db.Column(db.Integer, nullable=False, default=0)

    @property
    def target(self):
        return from_paise(self.target_paise)

    @property
    def saved(self):
        return from_paise(self.saved_paise)


REVIEW_PENDING = "pending"
REVIEW_ACCEPTED = "accepted"
REVIEW_REJECTED = "rejected"


class WeeklyReview(db.Model):
    """A review the agent wrote for one Monday-to-Sunday week.

    The agent only ever writes these rows. Accepting its suggestion records your
    decision; it doesn't change any rule by itself.
    """

    __tablename__ = "weekly_reviews"

    id = db.Column(db.Integer, primary_key=True)
    week_start = db.Column(db.Date, nullable=False, index=True)
    week_end = db.Column(db.Date, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=_utcnow, nullable=False)
    model = db.Column(db.String(64), nullable=False)
    summary = db.Column(db.Text, nullable=False)
    rules_held = db.Column(db.JSON, nullable=False, default=list)
    rules_slipped = db.Column(db.JSON, nullable=False, default=list)
    suggestion = db.Column(db.Text, nullable=False)
    suggestion_status = db.Column(db.String(16), nullable=False, default=REVIEW_PENDING)
    unbacked_amounts = db.Column(db.JSON, nullable=False, default=list)
    tool_log = db.Column(db.JSON, nullable=False, default=list)
