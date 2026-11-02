"""Behavioral intelligence, reporting, and coaching records.

Revision ID: 0003_behavioral_reporting
Revises: 0002_widen_sync_cursors
"""
from typing import Sequence, Union

from alembic import op

from ahsan_os.database import Base
from ahsan_os import models  # noqa: F401


revision: str = "0003_behavioral_reporting"
down_revision: Union[str, Sequence[str], None] = "0002_widen_sync_cursors"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


NEW_TABLES = [
    "coach_actions",
    "post_report_reflections",
    "report_revisions",
    "report_periods",
    "factor_attributions",
    "analysis_runs",
    "research_sources",
    "factor_definitions",
    "regimes",
    "context_observations",
    "daily_pulses",
]


def upgrade() -> None:
    Base.metadata.create_all(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    for table_name in NEW_TABLES:
        table = Base.metadata.tables[table_name]
        table.drop(bind=bind, checkfirst=True)
