"""Track when local coaching context was originally created.

Revision ID: 0004_context_source_created_at
Revises: 0003_behavioral_reporting
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0004_context_source_created_at"
down_revision: Union[str, Sequence[str], None] = "0003_behavioral_reporting"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {
        column["name"]
        for column in sa.inspect(bind).get_columns("context_observations")
    }
    if "source_created_at_utc" in columns:
        return

    with op.batch_alter_table("context_observations") as batch_op:
        batch_op.add_column(
            sa.Column("source_created_at_utc", sa.DateTime(timezone=True), nullable=True)
        )
    op.execute(
        sa.text(
            "UPDATE context_observations "
            "SET source_created_at_utc = occurred_at_utc "
            "WHERE source_created_at_utc IS NULL"
        )
    )
    with op.batch_alter_table("context_observations") as batch_op:
        batch_op.alter_column(
            "source_created_at_utc",
            existing_type=sa.DateTime(timezone=True),
            nullable=False,
        )


def downgrade() -> None:
    # This compatibility migration is intentionally forward-only. Fresh installs
    # already receive the field from revision 0003's metadata snapshot.
    pass
