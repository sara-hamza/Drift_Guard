"""Make all domain timestamps timezone-aware.

The initial schema declared only the `created_at`/`updated_at` mixin columns as
TIMESTAMPTZ; every domain timestamp was TIMESTAMP WITHOUT TIME ZONE. The services
record UTC-aware datetimes and Git commit times carry their own offset, so writing to
a naive column failed outright under asyncpg:

    invalid input for query argument $10: ... (can't subtract offset-naive and
    offset-aware datetimes)

which broke `netbox-sync` on `devices.last_synced_at`. Widening the columns to
TIMESTAMPTZ fixes the write path and stops the schema silently discarding offsets.

Existing values were written as UTC, so the conversion interprets them as UTC rather
than the server's local timezone, which would shift them.

Revision ID: b81c3f7d2a10
Revises: a705492c1bf4
"""
import sqlalchemy as sa
from alembic import op

revision = "b81c3f7d2a10"
down_revision = "a705492c1bf4"
branch_labels = None
depends_on = None

# (table, column, nullable)
COLUMNS = [
    ("sync_runs", "started_at", False),
    ("sync_runs", "finished_at", True),
    ("audit_logs", "at", False),
    ("devices", "last_synced_at", True),
    ("configs", "collected_at", False),
    ("config_history", "committed_at", True),
    ("parsed_state", "parsed_at", False),
    ("intended_state", "generated_at", False),
    ("drift_events", "first_detected", False),
    ("drift_events", "last_seen", False),
    ("drift_events", "resolved_at", True),
    ("compliance_results", "evaluated_at", False),
]


def upgrade() -> None:
    for table, column, nullable in COLUMNS:
        op.alter_column(
            table,
            column,
            type_=sa.DateTime(timezone=True),
            existing_type=sa.DateTime(),
            existing_nullable=nullable,
            # Stored values are already UTC; pin the conversion so they are not
            # reinterpreted in the database server's local timezone.
            postgresql_using=f"{column} AT TIME ZONE 'UTC'",
        )


def downgrade() -> None:
    for table, column, nullable in COLUMNS:
        op.alter_column(
            table,
            column,
            type_=sa.DateTime(),
            existing_type=sa.DateTime(timezone=True),
            existing_nullable=nullable,
            postgresql_using=f"{column} AT TIME ZONE 'UTC'",
        )
