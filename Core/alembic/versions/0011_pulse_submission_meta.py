"""Additive pulse field masks and revision provenance; no historical rewrites."""
from alembic import op
import sqlalchemy as sa

revision = '0011_pulse_submission_meta'
down_revision = '0010_delivery_narratives'
branch_labels = depends_on = None


def upgrade():
    if 'submission_meta' not in {c['name'] for c in sa.inspect(op.get_bind()).get_columns('daily_pulses')}:
        op.add_column('daily_pulses', sa.Column('submission_meta', sa.JSON(), nullable=True))


def downgrade():
    # Preserve correction provenance on application rollback.
    pass
