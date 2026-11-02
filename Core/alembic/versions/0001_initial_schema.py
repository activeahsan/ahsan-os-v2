"""Initial Ahsan OS V2 canonical schema.

Revision ID: 0001_initial_schema
Revises: None
"""
from typing import Sequence, Union

from alembic import op

from ahsan_os.database import Base
from ahsan_os import models  # noqa: F401


revision: str = "0001_initial_schema"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    Base.metadata.create_all(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    Base.metadata.drop_all(bind=op.get_bind(), checkfirst=True)
