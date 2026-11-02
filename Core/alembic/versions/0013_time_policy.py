"""Explicit time provenance and frozen report windows. No date rewrites."""
from alembic import op
import sqlalchemy as sa
revision='0013_time_policy'
down_revision='0012_commitment_archive'
branch_labels=depends_on=None


def upgrade():
    for table,column in [('events',sa.Column('time_policy_version',sa.Integer(),nullable=False,server_default='1')),
                         ('report_periods',sa.Column('policy_meta',sa.JSON(),nullable=True))]:
        if column.name not in {c['name'] for c in sa.inspect(op.get_bind()).get_columns(table)}:
            op.add_column(table,column)


def downgrade():
    pass
