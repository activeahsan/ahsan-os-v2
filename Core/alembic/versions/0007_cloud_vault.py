"""Add encrypted cloud vault storage; existing delivery remains Windows-only."""
from alembic import op
import sqlalchemy as sa

revision = '0007_cloud_vault'
down_revision = '0006_report_input_snapshot'
branch_labels = depends_on = None


def upgrade():
    existing_columns = {c['name'] for c in sa.inspect(op.get_bind()).get_columns('encrypted_envelopes')}
    if 'recipient_type' not in existing_columns:
        op.add_column('encrypted_envelopes', sa.Column('recipient_type', sa.String(32), nullable=False, server_default='windows'))
    if 'key_id' not in existing_columns:
        op.add_column('encrypted_envelopes', sa.Column('key_id', sa.String(64), nullable=True))
    # The historical initial migration builds current metadata on a fresh DB.
    # Production upgrades from 0006 still execute every additive table below.
    existing_tables = set(sa.inspect(op.get_bind()).get_table_names())
    if all(name in existing_tables for name in ('cloud_vaults','vault_documents','vault_revisions','vault_devices',
        'vault_pairings','vault_operations','vault_conflicts','vault_materializations','cloud_backup_runs')):
        return
    # These are additive tables. No existing event, XP or note data is rewritten.
    op.create_table('cloud_vaults',
        sa.Column('vault_id', sa.String(36), primary_key=True), sa.Column('user_id', sa.String(128), nullable=False, unique=True),
        sa.Column('sequence', sa.Integer(), nullable=False), sa.Column('stored_bytes', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True)))
    op.create_table('vault_documents',
        sa.Column('document_id', sa.String(36), primary_key=True),
        sa.Column('vault_id', sa.String(36), sa.ForeignKey('cloud_vaults.vault_id'), nullable=False),
        sa.Column('path_hmac', sa.String(64), nullable=False), sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('change_sequence', sa.Integer(), nullable=False), sa.Column('archived', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True)), sa.Column('updated_at', sa.DateTime(timezone=True)),
        sa.UniqueConstraint('vault_id', 'path_hmac', name='uq_vault_path'))
    op.create_table('vault_revisions',
        sa.Column('revision_id', sa.String(36), primary_key=True),
        sa.Column('document_id', sa.String(36), sa.ForeignKey('vault_documents.document_id'), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False), sa.Column('ciphertext', sa.LargeBinary(), nullable=False),
        sa.Column('checksum', sa.String(64), nullable=False), sa.Column('byte_count', sa.Integer(), nullable=False),
        sa.Column('source', sa.String(32), nullable=False), sa.Column('device_id', sa.String(36)),
        sa.Column('archived', sa.Boolean(), nullable=False), sa.Column('server_received_at', sa.DateTime(timezone=True)),
        sa.UniqueConstraint('document_id', 'revision', name='uq_vault_document_revision'))
    op.create_table('vault_devices',
        sa.Column('device_id', sa.String(36), primary_key=True),
        sa.Column('vault_id', sa.String(36), sa.ForeignKey('cloud_vaults.vault_id'), nullable=False),
        sa.Column('token_hash', sa.String(64), nullable=False, unique=True), sa.Column('label', sa.String(64), nullable=False),
        sa.Column('revoked_at', sa.DateTime(timezone=True)), sa.Column('last_seen_at', sa.DateTime(timezone=True)),
        sa.Column('acknowledged_cursor', sa.Integer(), nullable=False), sa.Column('created_at', sa.DateTime(timezone=True)))
    op.create_table('vault_pairings',
        sa.Column('pairing_id', sa.String(36), primary_key=True),
        sa.Column('vault_id', sa.String(36), sa.ForeignKey('cloud_vaults.vault_id'), nullable=False),
        sa.Column('code_hash', sa.String(64), nullable=False, unique=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False), sa.Column('consumed_at', sa.DateTime(timezone=True)))
    op.create_table('vault_operations',
        sa.Column('receipt_id', sa.String(36), primary_key=True),
        sa.Column('vault_id', sa.String(36), sa.ForeignKey('cloud_vaults.vault_id'), nullable=False),
        sa.Column('device_id', sa.String(36), nullable=False), sa.Column('operation_id', sa.String(128), nullable=False),
        sa.Column('fingerprint', sa.String(64), nullable=False), sa.Column('result', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True)),
        sa.UniqueConstraint('vault_id', 'device_id', 'operation_id', name='uq_vault_operation'))
    op.create_table('vault_conflicts',
        sa.Column('conflict_id', sa.String(36), primary_key=True),
        sa.Column('vault_id', sa.String(36), sa.ForeignKey('cloud_vaults.vault_id'), nullable=False),
        sa.Column('document_id', sa.String(36), sa.ForeignKey('vault_documents.document_id'), nullable=False),
        sa.Column('device_id', sa.String(36), nullable=False), sa.Column('base_revision', sa.Integer(), nullable=False),
        sa.Column('remote_revision', sa.Integer(), nullable=False), sa.Column('local_ciphertext', sa.LargeBinary(), nullable=False),
        sa.Column('resolved_at', sa.DateTime(timezone=True)), sa.Column('created_at', sa.DateTime(timezone=True)))
    op.create_table('vault_materializations',
        sa.Column('receipt_id', sa.String(36), primary_key=True),
        sa.Column('vault_id', sa.String(36), sa.ForeignKey('cloud_vaults.vault_id'), nullable=False),
        sa.Column('source_key', sa.String(256), nullable=False, unique=True), sa.Column('result', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True)))
    op.create_table('cloud_backup_runs',
        sa.Column('backup_id', sa.String(36), primary_key=True), sa.Column('backup_date', sa.String(10), nullable=False, unique=True),
        sa.Column('status', sa.String(32), nullable=False), sa.Column('checksum', sa.String(64)),
        sa.Column('verified_tables', sa.Integer()), sa.Column('failure_category', sa.String(64)),
        sa.Column('created_at', sa.DateTime(timezone=True)))
    for table in ('vault_documents', 'vault_devices', 'vault_pairings', 'vault_operations', 'vault_conflicts', 'vault_materializations'):
        op.create_index('ix_' + table + '_vault_id', table, ['vault_id'])
    op.create_index('ix_vault_revisions_document_id', 'vault_revisions', ['document_id'])


def downgrade():
    # Production rollback uses disabled flags, not schema destruction.
    raise RuntimeError('Cloud vault downgrade would delete notes; use feature-flag rollback.')
