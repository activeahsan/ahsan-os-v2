"""Encrypted vault records. No plaintext note paths or content columns."""
from datetime import datetime, timezone
from uuid import uuid4
from typing import Any
from sqlalchemy import JSON, DateTime, ForeignKey, LargeBinary, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from .database import Base

def new_id():
    return str(uuid4())


def utc_now():
    return datetime.now(timezone.utc)


class CloudVault(Base):
    __tablename__ = 'cloud_vaults'
    vault_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    sequence: Mapped[int] = mapped_column(default=0, nullable=False)
    stored_bytes: Mapped[int] = mapped_column(default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class VaultDocument(Base):
    __tablename__ = 'vault_documents'
    __table_args__ = (UniqueConstraint('vault_id', 'path_hmac', name='uq_vault_path'),)
    document_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    vault_id: Mapped[str] = mapped_column(ForeignKey('cloud_vaults.vault_id'), index=True)
    path_hmac: Mapped[str] = mapped_column(String(64), nullable=False)
    revision: Mapped[int] = mapped_column(default=0, nullable=False)
    change_sequence: Mapped[int] = mapped_column(default=0, nullable=False)
    archived: Mapped[bool] = mapped_column(default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class VaultRevision(Base):
    __tablename__ = 'vault_revisions'
    __table_args__ = (UniqueConstraint('document_id', 'revision', name='uq_vault_document_revision'),)
    revision_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    document_id: Mapped[str] = mapped_column(ForeignKey('vault_documents.document_id'), index=True)
    revision: Mapped[int] = mapped_column(nullable=False)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    byte_count: Mapped[int] = mapped_column(nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    device_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    archived: Mapped[bool] = mapped_column(default=False)
    server_received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class VaultDevice(Base):
    __tablename__ = 'vault_devices'
    device_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    vault_id: Mapped[str] = mapped_column(ForeignKey('cloud_vaults.vault_id'), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    label: Mapped[str] = mapped_column(String(64), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    acknowledged_cursor: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class VaultPairing(Base):
    __tablename__ = 'vault_pairings'
    pairing_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    vault_id: Mapped[str] = mapped_column(ForeignKey('cloud_vaults.vault_id'), index=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class VaultOperation(Base):
    __tablename__ = 'vault_operations'
    __table_args__ = (UniqueConstraint('vault_id', 'device_id', 'operation_id', name='uq_vault_operation'),)
    receipt_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    vault_id: Mapped[str] = mapped_column(ForeignKey('cloud_vaults.vault_id'), index=True)
    device_id: Mapped[str] = mapped_column(String(36), nullable=False)
    operation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class VaultConflict(Base):
    __tablename__ = 'vault_conflicts'
    conflict_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    vault_id: Mapped[str] = mapped_column(ForeignKey('cloud_vaults.vault_id'), index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey('vault_documents.document_id'))
    device_id: Mapped[str] = mapped_column(String(36), nullable=False)
    base_revision: Mapped[int] = mapped_column(nullable=False)
    remote_revision: Mapped[int] = mapped_column(nullable=False)
    local_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class VaultMaterialization(Base):
    __tablename__ = 'vault_materializations'
    receipt_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    vault_id: Mapped[str] = mapped_column(ForeignKey('cloud_vaults.vault_id'), index=True)
    source_key: Mapped[str] = mapped_column(String(256), unique=True, nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class CloudBackupRun(Base):
    __tablename__ = 'cloud_backup_runs'
    backup_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    backup_date: Mapped[str] = mapped_column(String(10), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    verified_tables: Mapped[int | None] = mapped_column(nullable=True)
    failure_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class JournalAttachment(Base):
    """Opaque cloud attachment; never included in Markdown device sync."""
    __tablename__='journal_attachments'
    __table_args__=(UniqueConstraint('user_id','journal_id','content_hmac',name='uq_journal_attachment_content'),)
    attachment_id:Mapped[str]=mapped_column(String(36),primary_key=True,default=new_id)
    user_id:Mapped[str]=mapped_column(String(128),nullable=False,index=True)
    journal_id:Mapped[str]=mapped_column(ForeignKey('coach_actions.action_id'),nullable=False,index=True)
    content_hmac:Mapped[str]=mapped_column(String(64),nullable=False)
    metadata_ciphertext:Mapped[bytes]=mapped_column(LargeBinary,nullable=False)
    ciphertext:Mapped[bytes|None]=mapped_column(LargeBinary,nullable=True)
    byte_count:Mapped[int]=mapped_column(nullable=False,default=0)
    state:Mapped[str]=mapped_column(String(32),nullable=False,default='awaiting_upload')
    token_hash:Mapped[str]=mapped_column(String(64),nullable=False)
    policy_fingerprint:Mapped[str]=mapped_column(String(64),nullable=False)
    expires_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),nullable=False)
    created_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utc_now)
