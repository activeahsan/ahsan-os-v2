"""Explicit conversation ownership; ambiguous legacy rows remain unavailable."""
from alembic import op
import sqlalchemy as sa

revision = '0008_conversation_owner'
down_revision = '0007_cloud_vault'
branch_labels = depends_on = None


def upgrade():
    columns = {c['name'] for c in sa.inspect(op.get_bind()).get_columns('conversations')}
    if 'user_id' not in columns:
        op.add_column('conversations', sa.Column('user_id', sa.String(128), nullable=True))
        op.create_index('ix_conversations_user_id', 'conversations', ['user_id'])
    if 'ciphertext' not in columns:
        op.add_column('conversations', sa.Column('ciphertext', sa.LargeBinary(), nullable=True))
    op.execute(sa.text('UPDATE conversations SET user_id = (SELECT events.user_id FROM events '
                       'WHERE events.event_id = conversations.event_id) WHERE user_id IS NULL '
                       'AND event_id IS NOT NULL'))
    # A recall audit can establish ownership of an otherwise eventless legacy
    # turn. Multiple possible owners remain deliberately unavailable.
    op.execute(sa.text("UPDATE conversations SET user_id = (SELECT MIN(user_id) FROM telegram_recall_audits "
        "WHERE telegram_recall_audits.source_event_id = conversations.source_event_id) WHERE user_id IS NULL "
        "AND source = 'telegram' AND (SELECT COUNT(DISTINCT user_id) FROM telegram_recall_audits "
        "WHERE telegram_recall_audits.source_event_id = conversations.source_event_id) = 1"))
    table=sa.table('conversations',sa.column('conversation_id'),sa.column('content'),
        sa.column('ciphertext',sa.LargeBinary()),sa.column('privacy_class'))
    rows=list(op.get_bind().execute(sa.select(table).where(table.c.content!='')).mappings())
    if rows:
        from ahsan_os.crypto import encrypt_secret
        from ahsan_os.settings import get_settings
        from ahsan_os.services.conversation_history import history_key
        from ahsan_os.privacy import deterministic_privacy
        key=history_key(get_settings())
        for row in rows:
            op.get_bind().execute(table.update().where(table.c.conversation_id==row['conversation_id']).values(
                ciphertext=encrypt_secret(row['content'].encode(),key),content='',
                privacy_class='local_only' if row['privacy_class']=='local_only' or deterministic_privacy(row['content']).value=='local_only' else 'sensitive'))
    # Preserve legacy encrypted entries, but remove explicitly local-only
    # Telegram prose from the set eligible for cloud model retrieval.
    from ahsan_os.settings import get_settings
    settings=get_settings()
    if settings.private_index_encryption_key:
        from ahsan_os.crypto import decrypt_secret
        from ahsan_os.privacy import deterministic_privacy
        memory=sa.table('private_memory_documents',sa.column('memory_id'),
            sa.column('source'),sa.column('ciphertext',sa.LargeBinary()),sa.column('privacy_class'))
        for row in op.get_bind().execute(sa.select(memory).where(memory.c.source=='telegram')).mappings():
            content=decrypt_secret(row['ciphertext'],settings.private_index_encryption_key).decode()
            if deterministic_privacy(content).value=='local_only':
                op.get_bind().execute(memory.update().where(memory.c.memory_id==row['memory_id']).values(privacy_class='local_only'))


def downgrade():
    # Retain additive privacy metadata on application rollback.
    pass
