"""Allow provider-owned calendar IDs and opaque sync tokens.

Revision ID: 0002_widen_sync_cursors
Revises: 0001_initial_schema
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0002_widen_sync_cursors"
down_revision: Union[str, Sequence[str], None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("sync_cursors") as batch_op:
        batch_op.alter_column(
            "target",
            existing_type=sa.String(length=64),
            type_=sa.String(length=512),
            existing_nullable=False,
        )
        batch_op.alter_column(
            "cursor_value",
            existing_type=sa.String(length=256),
            type_=sa.Text(),
            existing_nullable=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("sync_cursors") as batch_op:
        batch_op.alter_column(
            "cursor_value",
            existing_type=sa.Text(),
            type_=sa.String(length=256),
            existing_nullable=False,
        )
        batch_op.alter_column(
            "target",
            existing_type=sa.String(length=512),
            type_=sa.String(length=64),
            existing_nullable=False,
        )
