"""Source-aware sleep sample identities and immutable metric provenance."""
from alembic import op
import sqlalchemy as sa

revision = '0009_health_provenance'
down_revision = '0008_conversation_owner'
branch_labels = depends_on = None


def upgrade():
    columns = {c['name'] for c in sa.inspect(op.get_bind()).get_columns('metrics')}
    if 'provenance' not in columns:
        op.add_column('metrics', sa.Column('provenance', sa.JSON(), nullable=False, server_default=sa.text("'{}'")))
    if 'health_observations' not in sa.inspect(op.get_bind()).get_table_names():
        from ahsan_os.health_models import HealthObservation
        HealthObservation.__table__.create(op.get_bind())


def downgrade():
    pass  # Application rollback retains provenance and recoverable observations.
