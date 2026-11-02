"""Recoverable commitment overlay; no data is archived by migration."""
from alembic import op
import sqlalchemy as sa
revision = '0012_commitment_archive'
down_revision = '0011_pulse_submission_meta'
branch_labels = depends_on = None


def upgrade():
    if 'archived_at' not in {c['name'] for c in sa.inspect(op.get_bind()).get_columns('commitments')}:
        op.add_column('commitments',sa.Column('archived_at',sa.DateTime(timezone=True),nullable=True))


def downgrade():
    pass  # Retain archive tombstones on application rollback.
