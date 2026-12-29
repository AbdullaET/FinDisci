"""Database models for FinDisci v2.

Money columns hold whole paise (``*_paise`` integers). Use the ``amount``-style
properties to read them as ``Decimal`` rupees.
"""

from datetime import datetime, timezone

from .extensions import db
from .money import from_paise
from .owner import OwnedMixin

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


class MerchantCategory(OwnedMixin, db.Model):
    """Your correction for a merchant. It wins over keyword rules."""

    __tablename__ = "merchant_categories"

    id = db.Column(db.Integer, primary_key=True)
    merchant = db.Column(db.String(128), nullable=False)
    category_id = db.Column(db.Integer, db.ForeignKey("categories.id"), nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)

    category = db.relationship("Category")

    __table_args__ = (db.UniqueConstraint("user_id", "merchant",
                                          name="uq_merchant_categories_user_merchant"),)


class ImportBatch(OwnedMixin, db.Model):
    """One statement file (or v1 database) imported at one time."""

    __tablename__ = "import_batches"

    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(255), nullable=False)
    imported_at = db.Column(db.DateTime(timezone=True), default=_utcnow, nullable=False)
    added = db.Column(db.Integer, default=0, nullable=False)
    duplicates = db.Column(db.Integer, default=0, nullable=False)
    skipped_lines = db.Column(db.Integer, default=0, nullable=False)


class Transaction(OwnedMixin, db.Model):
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
    fingerprint = db.Column(db.String(64), nullable=True)  # unique per user
    import_batch_id = db.Column(db.Integer, db.ForeignKey("import_batches.id"), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=_utcnow, nullable=False)

    category = db.relationship("Category")
    import_batch = db.relationship("ImportBatch")

    __table_args__ = (
        db.CheckConstraint("amount_paise > 0", name="ck_transactions_amount_positive"),
        db.CheckConstraint("direction IN ('debit', 'credit')", name="ck_transactions_direction"),
        # Per user, so two people can import the same statement.
        db.UniqueConstraint("user_id", "fingerprint", name="uq_transactions_user_fingerprint"),
    )

    @property
    def amount(self):
        return from_paise(self.amount_paise)


class MoneyRule(OwnedMixin, db.Model):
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


class Goal(OwnedMixin, db.Model):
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


class WeeklyReview(OwnedMixin, db.Model):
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
    # The model's own view on whether this week needs your attention (milestone 3).
    # None for reviews written before the field existed.
    speak_up = db.Column(db.Boolean, nullable=True)
    # "page" when you asked for it, "schedule" when the scheduler wrote it.
    trigger = db.Column(db.String(16), nullable=False, default="page")


def utc_naive(value: datetime | None = None) -> datetime:
    """A moment as naive UTC, the form SQLite stores and hands back.

    Naive input is taken as local time, so ``--now 2026-11-24T09:00`` means
    9 in the morning where you are.
    """
    if value is None:
        return datetime.now(timezone.utc).replace(tzinfo=None)
    return value.astimezone(timezone.utc).replace(tzinfo=None)


PURCHASE_WAITING = "waiting"
PURCHASE_BOUGHT = "bought"
PURCHASE_DROPPED = "dropped"


class PlannedPurchase(OwnedMixin, db.Model):
    """Something you want to buy, waiting out its cooling-off period first.

    Times are naive UTC (see ``utc_naive``). FinDisci never buys anything; it
    only tells you when the wait is over and records what you decided.
    """

    __tablename__ = "planned_purchases"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(128), nullable=False)
    amount_paise = db.Column(db.Integer, nullable=False)
    category_id = db.Column(db.Integer, db.ForeignKey("categories.id"), nullable=True)
    note = db.Column(db.String(255), nullable=True)
    added_at = db.Column(db.DateTime, nullable=False)
    wait_hours = db.Column(db.Integer, nullable=False)
    ready_at = db.Column(db.DateTime, nullable=False, index=True)
    status = db.Column(db.String(16), nullable=False, default=PURCHASE_WAITING)
    decided_at = db.Column(db.DateTime, nullable=True)

    category = db.relationship("Category")

    __table_args__ = (
        db.CheckConstraint("amount_paise > 0", name="ck_planned_purchases_amount_positive"),
        db.CheckConstraint("wait_hours > 0", name="ck_planned_purchases_wait_positive"),
    )

    @property
    def amount(self):
        return from_paise(self.amount_paise)

    def is_ready(self, now: datetime | None = None) -> bool:
        return self.status == PURCHASE_WAITING and utc_naive(now) >= self.ready_at


class Nudge(OwnedMixin, db.Model):
    """A short message FinDisci decided was worth your attention.

    ``dedupe_key`` is unique for each user, so the same thing is never said
    twice: for example ``rule:3:2026-11:broken`` for rule 3 going over its
    limit in November.
    """

    __tablename__ = "nudges"

    id = db.Column(db.Integer, primary_key=True)
    created_at = db.Column(db.DateTime, nullable=False, index=True)  # naive UTC
    kind = db.Column(db.String(32), nullable=False)
    priority = db.Column(db.Integer, nullable=False)  # lower speaks first
    dedupe_key = db.Column(db.String(128), nullable=False)  # unique per user
    message = db.Column(db.Text, nullable=False)
    # Where the nudge's link goes: a Flask endpoint and its arguments.
    endpoint = db.Column(db.String(64), nullable=False)
    endpoint_args = db.Column(db.JSON, nullable=False, default=dict)
    dismissed_at = db.Column(db.DateTime, nullable=True)

    __table_args__ = (db.UniqueConstraint("user_id", "dedupe_key", name="uq_nudges_user_dedupe_key"),)


JOB_RUNNING = "running"
JOB_OK = "ok"
JOB_FAILED = "failed"


class JobRun(OwnedMixin, db.Model):
    """One scheduled job for one period, such as the weekly review for 2026-W47.

    Each user's jobs run on their own data. ``(user_id, job, period_key)`` is
    unique. That one constraint makes jobs safe to run from cron, a loop and a
    button at the same time: whoever inserts the row first does the work,
    everyone else sees it is taken.
    """

    __tablename__ = "job_runs"

    id = db.Column(db.Integer, primary_key=True)
    job = db.Column(db.String(32), nullable=False)
    period_key = db.Column(db.String(32), nullable=False)
    status = db.Column(db.String(16), nullable=False)
    attempts = db.Column(db.Integer, nullable=False, default=1)
    started_at = db.Column(db.DateTime, nullable=False)  # naive UTC, latest attempt
    finished_at = db.Column(db.DateTime, nullable=True)
    detail = db.Column(db.Text, nullable=True)

    __table_args__ = (db.UniqueConstraint("user_id", "job", "period_key",
                                          name="uq_job_runs_user_job_period"),)


class AdviserConversation(OwnedMixin, db.Model):
    """A thread of questions to the adviser, so follow-ups keep their context."""

    __tablename__ = "adviser_conversations"

    id = db.Column(db.Integer, primary_key=True)
    created_at = db.Column(db.DateTime(timezone=True), default=_utcnow, nullable=False)
    title = db.Column(db.String(160), nullable=False)
    turns = db.relationship("AdviserTurn", back_populates="conversation",
                            order_by="AdviserTurn.position", cascade="all, delete-orphan")


class AdviserTurn(db.Model):
    """One question and the adviser's answer, with the plan it followed.

    Like weekly reviews, these are the only rows the adviser writes. It never
    changes a transaction, rule or goal.
    """

    __tablename__ = "adviser_turns"

    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(db.Integer, db.ForeignKey("adviser_conversations.id"),
                                nullable=False, index=True)
    position = db.Column(db.Integer, nullable=False)  # 1 for the first question
    created_at = db.Column(db.DateTime(timezone=True), default=_utcnow, nullable=False)
    as_of = db.Column(db.Date, nullable=False)  # the day the adviser took as "today"
    question = db.Column(db.Text, nullable=False)
    model = db.Column(db.String(64), nullable=False)
    answer = db.Column(db.Text, nullable=False)
    # yes, no, yes_but, not_enough_data or not_yes_no
    verdict = db.Column(db.String(24), nullable=False)
    reasoning = db.Column(db.JSON, nullable=False, default=list)   # explanation steps
    caveats = db.Column(db.JSON, nullable=False, default=list)
    follow_ups = db.Column(db.JSON, nullable=False, default=list)  # suggested next questions
    plan = db.Column(db.JSON, nullable=False, default=list)        # final [{step, status}]
    plan_versions = db.Column(db.Integer, nullable=False, default=1)
    tool_log = db.Column(db.JSON, nullable=False, default=list)
    unbacked_amounts = db.Column(db.JSON, nullable=False, default=list)
    rounds = db.Column(db.Integer, nullable=False, default=0)
    conversation = db.relationship("AdviserConversation", back_populates="turns")

    __table_args__ = (db.UniqueConstraint("conversation_id", "position",
                                          name="uq_adviser_turns_position"),)


# Roles, from most to least access. Everyone sees only their own money data
# (see owner.py); the role decides what they can do with it.
ROLE_ADMIN = "admin"    # everything, plus managing who can sign in and the shared categories
ROLE_EDITOR = "editor"  # read and change their money data, run the agents
ROLE_VIEWER = "viewer"  # read only
ROLES = (ROLE_ADMIN, ROLE_EDITOR, ROLE_VIEWER)


class User(db.Model):
    """Someone who can sign in to the web app.

    The password is stored only as a salted scrypt hash. ``session_token`` is
    what the sign-in cookie names, so changing it (on a new password, a role
    change or deactivation) signs that person out everywhere.
    """

    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False)  # stored lower-case
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(16), nullable=False, default=ROLE_VIEWER)
    active = db.Column(db.Boolean, nullable=False, default=True)
    session_token = db.Column(db.String(64), unique=True, nullable=False)
    failed_logins = db.Column(db.Integer, nullable=False, default=0)
    locked_until = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=_utcnow, nullable=False)
    password_changed_at = db.Column(db.DateTime(timezone=True), default=_utcnow, nullable=False)
    last_login_at = db.Column(db.DateTime(timezone=True), nullable=True)

    __table_args__ = (
        db.CheckConstraint("role IN ('admin', 'editor', 'viewer')", name="ck_users_role"),
    )

    # The four members Flask-Login expects.
    @property
    def is_authenticated(self):
        return True

    @property
    def is_active(self):
        return bool(self.active)

    @property
    def is_anonymous(self):
        return False

    def get_id(self):
        return self.session_token

    @property
    def is_admin(self):
        return self.role == ROLE_ADMIN

    @property
    def can_edit(self):
        return self.role in (ROLE_ADMIN, ROLE_EDITOR)

    def __repr__(self):
        return f"<User {self.username} ({self.role})>"
