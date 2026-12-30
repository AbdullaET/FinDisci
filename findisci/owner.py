"""Whose money data this is.

Every record that holds money data (transactions, imports, money rules, goals,
the cooling-off list, nudges, scheduled runs, weekly reviews, adviser
conversations and merchant fixes) belongs to one user through its ``user_id``
column. Everyone sees and changes only their own records, admins included:
an admin manages who can sign in, not other people's money.

Like the role checks in ``auth.py``, the rule lives in one place so a new page,
query or command is covered without anyone remembering to add a filter:

- **Reading.** Every ORM ``SELECT``, ``UPDATE`` and ``DELETE`` gets
  ``user_id = <owner>`` added for each owned table it touches, including joins,
  subqueries and sums. With no owner set, owned tables read as empty: the rule
  fails closed, never open.
- **Writing.** Before a flush, a new owned record with no owner gets the
  current owner; adding, changing or deleting a record that belongs to someone
  else raises ``NotYourData``. With no owner set, nothing owned can be written.

Who the owner is:

- In a web request, the signed-in user. Nothing else can change that.
- Anywhere else (``flask ...`` commands, scheduled runs, the MCP server), whoever
  ``acting_as(user)`` names. Commands take ``--user NAME`` (or
  ``FINDISCI_USER``) and default to the only account when there is just one.

``all_owners()`` switches the rule off for the few jobs that work across
everyone: finding whose scheduled jobs to run, pruning old job records and
giving records from before sign-in existed to their owner.

``session.get`` answers from the session's memory without asking the database
when it has seen a row before, so pages look records up with ``owned_or_404``
instead, which always asks the database and checks the owner.
"""

import os
from contextlib import contextmanager
from contextvars import ContextVar

from flask import abort, has_request_context
from sqlalchemy import event, false, inspect
from sqlalchemy.orm import Session, declared_attr, with_loader_criteria

from .extensions import db

_acting_as: ContextVar[int | None] = ContextVar("findisci_acting_as", default=None)
_all_owners: ContextVar[bool] = ContextVar("findisci_all_owners", default=False)
_resolving: ContextVar[bool] = ContextVar("findisci_resolving_owner", default=False)


class OwnedMixin:
    """Gives a model a ``user_id`` and puts it under the rule above."""

    @declared_attr
    def user_id(cls):
        return db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)


class NotYourData(PermissionError):
    """An attempt to write a record without an owner, or someone else's record."""


class OwnerError(ValueError):
    """No user, or no single user, to act as. Worded for the person."""


# --- Who is acting --------------------------------------------------------------


def current_owner_id() -> int | None:
    """The id whose data this code may see, or None if there is none."""
    if has_request_context():
        if _resolving.get():
            # Flask-Login is loading the signed-in user right now; that query
            # reads the users table, which isn't owned.
            return None
        token = _resolving.set(True)
        try:
            from flask_login import current_user

            if current_user and current_user.is_authenticated:
                return current_user.id
            return None
        finally:
            _resolving.reset(token)
    return _acting_as.get()


def require_owner_id() -> int:
    owner = current_owner_id()
    if owner is None:
        raise NotYourData("No user is signed in or named, so FinDisci won't read or write money data.")
    return owner


@contextmanager
def acting_as(user):
    """Run the block as ``user`` (a User or an id) outside a web request."""
    user_id = user if isinstance(user, int) else user.id
    token = _acting_as.set(user_id)
    try:
        yield
    finally:
        _acting_as.reset(token)


@contextmanager
def all_owners():
    """Run the block across every user's records. Only for system jobs."""
    token = _all_owners.set(True)
    try:
        yield
    finally:
        _all_owners.reset(token)


def resolve_user(username: str | None = None):
    """The user a command acts for: the one named, else FINDISCI_USER, else the only one."""
    from .models import User

    name = (username or os.environ.get("FINDISCI_USER") or "").strip().lower()
    if name:
        user = User.query.filter_by(username=name).first()
        if user is None:
            raise OwnerError(f"There is no user called {name}.")
        if not user.active:
            raise OwnerError(f"{name}'s account is switched off.")
        return user
    active = User.query.filter_by(active=True).order_by(User.id).limit(2).all()
    if not active:
        raise OwnerError("No one has an account yet, so there's no one for this data to belong to. "
                         "Make yours first: flask --app findisci create-user yourname")
    if len(active) > 1:
        raise OwnerError("More than one person can sign in, so say whose data this is with "
                         "--user NAME (or set FINDISCI_USER).")
    return active[0]


def owned_or_404(model, record_id):
    """One of the current owner's records by id, or a 404 for anyone else's."""
    if record_id is None:
        abort(404)
    record = model.query.filter(model.id == record_id,
                                model.user_id == require_owner_id()).first()
    if record is None:
        abort(404)
    return record


def owned_or_none(model, record_id):
    if record_id is None:
        return None
    owner = current_owner_id()
    if owner is None:
        return None
    return model.query.filter(model.id == record_id, model.user_id == owner).first()


# --- The rule, enforced on every query and flush ----------------------------------


def _deny_all(cls):
    return false()


@event.listens_for(Session, "do_orm_execute")
def _only_the_owners_rows(state):
    if _all_owners.get() or state.is_column_load:
        return
    if not (state.is_select or state.is_update or state.is_delete):
        return
    owner = current_owner_id()
    if owner is None:
        criteria = with_loader_criteria(OwnedMixin, _deny_all, include_aliases=True)
    else:
        criteria = with_loader_criteria(OwnedMixin, lambda cls: cls.user_id == owner,
                                        include_aliases=True)
    state.statement = state.statement.options(criteria)


@event.listens_for(Session, "before_flush")
def _stamp_and_check_owner(session, _flush_context, _instances):
    if _all_owners.get():
        return
    owned_new = [o for o in session.new if isinstance(o, OwnedMixin)]
    owned_changed = [o for o in list(session.dirty) + list(session.deleted)
                     if isinstance(o, OwnedMixin)]
    if not owned_new and not owned_changed:
        return
    owner = require_owner_id()
    for record in owned_new:
        if record.user_id is None:
            record.user_id = owner
        elif record.user_id != owner:
            raise NotYourData(f"Refusing to add a {type(record).__name__} for another user.")
    for record in owned_changed:
        # Compare with the owner it was loaded with, so a record can't be moved
        # to another user by setting user_id either.
        history = inspect(record).attrs.user_id.history
        loaded_owner = history.deleted[0] if history.deleted else record.user_id
        if loaded_owner != owner or record.user_id != owner:
            raise NotYourData(f"Refusing to change another user's {type(record).__name__}.")


# --- Records from before sign-in ---------------------------------------------------


def owned_models():
    """Every model whose records belong to a user."""
    return sorted(OwnedMixin.__subclasses__(), key=lambda m: m.__tablename__)


def unowned_count() -> int:
    """Records with no owner yet, which nobody can see."""
    with all_owners():
        return sum(m.query.filter(m.user_id.is_(None)).count() for m in owned_models())


def assign_unowned(user) -> int:
    """Give every record that has no owner to ``user``. Returns how many moved."""
    from sqlalchemy.exc import IntegrityError

    moved = 0
    with all_owners():
        try:
            for model in owned_models():
                moved += (model.query.filter(model.user_id.is_(None))
                          .update({model.user_id: user.id}, synchronize_session=False))
            db.session.commit()
        except IntegrityError as exc:
            db.session.rollback()
            raise OwnerError(f"{user.username} already has some of the same records (for example "
                             "the same statement imported twice), so nothing was moved.") from exc
    return moved
