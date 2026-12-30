"""money data belongs to a user

Every table that holds money data gets a ``user_id``. Records that were there
before (when everyone saw the same data) go to the first admin, the account
made with ``flask --app findisci create-user``; if there is no admin, to the
first user. If nobody has an account yet they stay without an owner, nobody
sees them, and ``flask --app findisci assign-unowned NAME`` gives them to
someone later.

Uniqueness that used to be across everyone becomes per user: a statement row's
fingerprint, a merchant fix, a nudge's dedupe key and a scheduled job's period.

Revision ID: 9c4e2f7a1b3d
Revises: 6a7cef787eef
Create Date: 2026-12-29 12:30:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '9c4e2f7a1b3d'
down_revision = '6a7cef787eef'
branch_labels = None
depends_on = None

OWNED_TABLES = [
    "merchant_categories", "import_batches", "transactions", "money_rules", "goals",
    "weekly_reviews", "planned_purchases", "nudges", "job_runs", "adviser_conversations",
]

# SQLite keeps no names for the original unnamed UNIQUE constraints; this
# convention names them as Alembic reflects the table, so they can be dropped.
NAMING = {"uq": "uq_%(table_name)s_%(column_0_name)s"}

# table: (constraint to drop, its columns, new constraint, its columns)
UNIQUES = {
    "transactions": ("uq_transactions_fingerprint", ["fingerprint"],
                     "uq_transactions_user_fingerprint", ["user_id", "fingerprint"]),
    "merchant_categories": ("uq_merchant_categories_merchant", ["merchant"],
                            "uq_merchant_categories_user_merchant", ["user_id", "merchant"]),
    "nudges": ("uq_nudges_dedupe_key", ["dedupe_key"],
               "uq_nudges_user_dedupe_key", ["user_id", "dedupe_key"]),
    "job_runs": ("uq_job_runs_job_period", ["job", "period_key"],
                 "uq_job_runs_user_job_period", ["user_id", "job", "period_key"]),
}


def first_owner_id(bind):
    """The first admin's id, else the first user's, else None."""
    row = bind.execute(sa.text(
        "SELECT id FROM users WHERE role = 'admin' ORDER BY id LIMIT 1")).first()
    if row is None:
        row = bind.execute(sa.text("SELECT id FROM users ORDER BY id LIMIT 1")).first()
    return row[0] if row else None


def upgrade():
    for table in OWNED_TABLES:
        with op.batch_alter_table(table, naming_convention=NAMING, recreate="always") as batch_op:
            batch_op.add_column(sa.Column('user_id', sa.Integer(), nullable=True))
            batch_op.create_index(batch_op.f(f'ix_{table}_user_id'), ['user_id'], unique=False)
            batch_op.create_foreign_key(f'fk_{table}_user_id_users', 'users', ['user_id'], ['id'])
            if table in UNIQUES:
                old, _old_cols, new, new_cols = UNIQUES[table]
                batch_op.drop_constraint(old, type_='unique')
                batch_op.create_unique_constraint(new, new_cols)

    bind = op.get_bind()
    owner = first_owner_id(bind)
    if owner is not None:
        for table in OWNED_TABLES:
            bind.execute(sa.text(f"UPDATE {table} SET user_id = :owner WHERE user_id IS NULL"),
                         {"owner": owner})


def downgrade():
    # Going back means everyone shares one set of data again. If two people
    # have the same statement row, merchant fix, nudge or job period, the old
    # unique constraints can't hold both. Stop rather than delete anyone's data.
    bind = op.get_bind()
    for table, (_old, old_cols, _new, _new_cols) in UNIQUES.items():
        cols = ", ".join(old_cols)
        not_null = " AND ".join(f"{c} IS NOT NULL" for c in old_cols)
        clash = bind.execute(sa.text(
            f"SELECT 1 FROM {table} WHERE {not_null} GROUP BY {cols} HAVING COUNT(*) > 1 LIMIT 1")).first()
        if clash:
            raise RuntimeError(
                f"Can't downgrade: two users have the same rows in {table}. "
                "Remove one user's copy first, or stay on this version.")
    for table in OWNED_TABLES:
        with op.batch_alter_table(table, naming_convention=NAMING, recreate="always") as batch_op:
            if table in UNIQUES:
                old, old_cols, new, _new_cols = UNIQUES[table]
                batch_op.drop_constraint(new, type_='unique')
                batch_op.create_unique_constraint(old, old_cols)
            batch_op.drop_constraint(f'fk_{table}_user_id_users', type_='foreignkey')
            batch_op.drop_index(batch_op.f(f'ix_{table}_user_id'))
            batch_op.drop_column('user_id')
