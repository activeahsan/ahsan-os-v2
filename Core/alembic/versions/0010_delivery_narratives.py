"""Explicit delivery ownership and revision-bound report narrative artifacts."""
from alembic import op
import sqlalchemy as sa

revision = '0010_delivery_narratives'
down_revision = '0009_health_provenance'
branch_labels = depends_on = None


def upgrade():
    bind = op.get_bind()
    if 'user_id' not in {c['name'] for c in sa.inspect(bind).get_columns('projection_outbox')}:
        op.add_column('projection_outbox',sa.Column('user_id',sa.String(128),nullable=True))
        op.create_index('ix_projection_outbox_user_id','projection_outbox',['user_id'])
    op.execute(sa.text('UPDATE projection_outbox SET user_id = (SELECT events.user_id FROM events '
        'WHERE events.event_id = projection_outbox.event_id) WHERE user_id IS NULL AND event_id IS NOT NULL'))
    from ahsan_os.settings import get_settings
    settings=get_settings()
    outbox=sa.table('projection_outbox',sa.column('job_id'),sa.column('user_id'),sa.column('payload',sa.JSON()))
    envelope=sa.table('encrypted_envelopes',sa.column('envelope_id'),sa.column('user_id'))
    action=sa.table('coach_actions',sa.column('action_id'),sa.column('user_id'))
    document=sa.table('vault_documents',sa.column('document_id'),sa.column('vault_id'))
    vault=sa.table('cloud_vaults',sa.column('vault_id'),sa.column('user_id'))
    for row in bind.execute(sa.select(outbox).where(outbox.c.user_id.is_(None))).mappings():
        payload=row['payload'] or {};owners=set()
        for table,key in ((envelope,'envelope_id'),(action,'action_id')):
            if payload.get(key):
                owner=bind.scalar(sa.select(table.c.user_id).where(table.c[key]==payload[key]))
                if owner:owners.add(owner)
        if payload.get('document_id'):
            owner=bind.scalar(sa.select(vault.c.user_id).select_from(document.join(vault,document.c.vault_id==vault.c.vault_id))
                .where(document.c.document_id==payload['document_id']))
            if owner:owners.add(owner)
        if settings.telegram_allowed_user_id is not None and str(payload.get('chat_id'))==str(settings.telegram_allowed_user_id):
            owners.add(settings.user_id)
        if len(owners)==1:
            bind.execute(outbox.update().where(outbox.c.job_id==row['job_id']).values(user_id=owners.pop()))
    if 'narrative' not in {c['name'] for c in sa.inspect(bind).get_columns('report_revisions')}:
        op.add_column('report_revisions',sa.Column('narrative',sa.JSON(),nullable=True))


def downgrade():
    pass
