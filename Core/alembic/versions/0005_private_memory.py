"""Encrypted private recall index and content-free Telegram recall audits."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0005_private_memory"
down_revision: Union[str, Sequence[str], None] = "0004_context_source_created_at"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "private_memory_documents" not in tables:
        op.create_table(
            "private_memory_documents",
            sa.Column("memory_id", sa.String(length=36), nullable=False),
            sa.Column("user_id", sa.String(length=128), nullable=False),
            sa.Column("document_id", sa.String(length=256), nullable=False),
            sa.Column("source", sa.String(length=64), nullable=False),
            sa.Column("source_event_id", sa.String(length=256), nullable=True),
            sa.Column("document_type", sa.String(length=64), nullable=False, server_default="note"),
            sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("checksum", sa.String(length=64), nullable=False),
            sa.Column("source_path_hash", sa.String(length=64), nullable=True),
            sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
            sa.Column("token_hmacs", sa.JSON(), nullable=False),
            sa.Column("occurred_at_utc", sa.DateTime(timezone=True), nullable=False),
            sa.Column("source_created_at_utc", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("privacy_class", sa.String(length=32), nullable=False, server_default="local_only"),
            sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("memory_id"),
            sa.UniqueConstraint("user_id", "document_id", name="uq_private_memory_user_document"),
        )
        op.create_index("ix_private_memory_documents_user_id", "private_memory_documents", ["user_id"])
        op.create_index("ix_private_memory_user_occurred", "private_memory_documents", ["user_id", "occurred_at_utc"])
        op.create_index("ix_private_memory_user_synced", "private_memory_documents", ["user_id", "last_synced_at"])

    if "telegram_recall_audits" not in tables:
        op.create_table(
            "telegram_recall_audits",
            sa.Column("audit_id", sa.String(length=36), nullable=False),
            sa.Column("user_id", sa.String(length=128), nullable=False),
            sa.Column("source_event_id", sa.String(length=256), nullable=False),
            sa.Column("query_hash", sa.String(length=64), nullable=False),
            sa.Column("response_hash", sa.String(length=64), nullable=True),
            sa.Column("tools_used", sa.JSON(), nullable=False),
            sa.Column("private_context_used", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("date_from", sa.Date(), nullable=True),
            sa.Column("date_to", sa.Date(), nullable=True),
            sa.Column("status", sa.String(length=32), nullable=False, server_default="completed"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("audit_id"),
            sa.UniqueConstraint("user_id", "source_event_id", name="uq_recall_audit_user_source_event"),
        )
        op.create_index("ix_telegram_recall_audits_user_id", "telegram_recall_audits", ["user_id"])
        op.create_index("ix_recall_audit_user_created", "telegram_recall_audits", ["user_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_recall_audit_user_created", table_name="telegram_recall_audits")
    op.drop_index("ix_telegram_recall_audits_user_id", table_name="telegram_recall_audits")
    op.drop_table("telegram_recall_audits")
    op.drop_index("ix_private_memory_user_synced", table_name="private_memory_documents")
    op.drop_index("ix_private_memory_user_occurred", table_name="private_memory_documents")
    op.drop_index("ix_private_memory_documents_user_id", table_name="private_memory_documents")
    op.drop_table("private_memory_documents")
