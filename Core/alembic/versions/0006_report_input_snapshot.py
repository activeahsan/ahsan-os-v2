"""Add immutable report inputs without rewriting published report revisions."""
from alembic import op
import sqlalchemy as sa

revision = "0006_report_input_snapshot"
down_revision = "0005_private_memory"
branch_labels = None
depends_on = None


def upgrade():
    existing = {c['name'] for c in sa.inspect(op.get_bind()).get_columns('report_periods')}
    for column in (
        sa.Column('input_snapshot', sa.JSON(), nullable=True),
        sa.Column('snapshot_hash', sa.String(64), nullable=True),
        sa.Column('snapshot_locked_at', sa.DateTime(timezone=True), nullable=True),
    ):
        if column.name not in existing:
            op.add_column('report_periods', column)


def downgrade():
    # Removing this metadata never modifies the published revision ledger.
    for name in ('snapshot_locked_at', 'snapshot_hash', 'input_snapshot'):
        op.drop_column('report_periods', name)
