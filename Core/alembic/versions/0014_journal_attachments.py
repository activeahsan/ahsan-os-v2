"""Add encrypted cloud attachments only; no historical data transformation."""
from alembic import op
import sqlalchemy as sa
revision='0014_journal_attachments'
down_revision='0013_time_policy'
branch_labels=depends_on=None


def upgrade():
    if 'journal_attachments' not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table('journal_attachments',
            sa.Column('attachment_id',sa.String(36),primary_key=True),
            sa.Column('user_id',sa.String(128),nullable=False),
            sa.Column('journal_id',sa.String(36),sa.ForeignKey('coach_actions.action_id'),nullable=False),
            sa.Column('content_hmac',sa.String(64),nullable=False),
            sa.Column('metadata_ciphertext',sa.LargeBinary(),nullable=False),
            sa.Column('ciphertext',sa.LargeBinary(),nullable=True),
            sa.Column('byte_count',sa.Integer(),nullable=False),
            sa.Column('state',sa.String(32),nullable=False),
            sa.Column('token_hash',sa.String(64),nullable=False),
            sa.Column('policy_fingerprint',sa.String(64),nullable=False),
            sa.Column('expires_at',sa.DateTime(timezone=True),nullable=False),
            sa.Column('created_at',sa.DateTime(timezone=True),nullable=False),
            sa.UniqueConstraint('user_id','journal_id','content_hmac',name='uq_journal_attachment_content'))
        op.create_index('ix_journal_attachments_user_id','journal_attachments',['user_id'])
        op.create_index('ix_journal_attachments_journal_id','journal_attachments',['journal_id'])


def downgrade():
    # Preserve encrypted originals on application rollback. No destructive drop.
    pass
