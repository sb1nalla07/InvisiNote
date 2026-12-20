"""Separate delivery time (alarms.due) from completion deadline."""

from alembic import op

revision = "002"
down_revision = "001"


def upgrade():
    # A legacy 'wanted' date was a preferred start. Never promote it to a due date.
    op.execute("""
        ALTER TABLE tasks
          ADD COLUMN hard_due timestamptz,
          ADD COLUMN lead_minutes integer NOT NULL DEFAULT 1440 CHECK (lead_minutes BETWEEN 1 AND 525600),
          ADD COLUMN later_minutes integer NOT NULL DEFAULT 60 CHECK (later_minutes BETWEEN 1 AND 10080),
          ADD COLUMN automatic boolean NOT NULL DEFAULT false
    """)


def downgrade():
    op.execute(
        "ALTER TABLE tasks DROP COLUMN automatic, DROP COLUMN later_minutes, DROP COLUMN lead_minutes, DROP COLUMN hard_due"
    )
