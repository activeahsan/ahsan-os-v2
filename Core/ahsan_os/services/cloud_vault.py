"""Owner-scoped encrypted documents with durable, revision-checked receipts.

This module never commits: callers commit documents, receipts and acknowledgements
in one transaction. The vault row serializes quota and revision changes on PG.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import unicodedata
from datetime import timedelta, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..crypto import encrypt_secret, decrypt_secret
from ..settings import Settings
from ..vault_policy import credential_path,credential_content
from ..vault_models import (CloudVault, VaultDocument, VaultRevision, VaultDevice,
    VaultPairing, VaultOperation, VaultConflict, utc_now)


class VaultError(Exception):
    def __init__(self, code: str, status: int = 409):
        self.code, self.status = code, status
        super().__init__(code)


class Mutation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    operation_id: str = Field(min_length=8, max_length=128, pattern=r'^[A-Za-z0-9:_-]+$')
    kind: Literal['create', 'update', 'rename', 'archive', 'restore', 'resolve']
    document_id: str | None = Field(default=None, max_length=36)
    base_revision: int = Field(default=0, ge=0)
    path: str | None = Field(default=None, max_length=1024)
    content: str | None = None
    conflict_id: str | None = Field(default=None, max_length=36)
    resolution: Literal['local','remote','merged'] | None = None
    confirmed: bool = False


def require_enabled(settings: Settings):
    if not settings.cloud_vault_enabled or not settings.cloud_vault_encryption_key:
        raise VaultError('cloud_vault_disabled', 503)


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def normalize_path(path: str) -> str:
    path = unicodedata.normalize('NFC', path)
    parts = path.split('/')
    if credential_path(path):raise VaultError('credential_content_not_synced',422)
    if (len(path.encode('utf-8')) > 1024 or not path.lower().endswith('.md')
        or any(not p or p in ('.', '..') or p.startswith('.') or p[-1:] in (' ', '.') for p in parts)
        or any(c in path for c in '\\:\x00<>|?*') or any(ord(c) < 32 for c in path)):
        raise VaultError('unsupported_note_path', 422)
    # Disallow Windows reserved names on every device, not just Windows.
    if any(p.split('.')[0].upper() in {'CON','PRN','AUX','NUL', *(f'COM{i}' for i in range(1,10)), *(f'LPT{i}' for i in range(1,10))} for p in parts):
        raise VaultError('unsupported_note_path', 422)
    return path


def path_digest(path: str, settings: Settings) -> str:
    key = base64.urlsafe_b64decode(settings.cloud_vault_encryption_key)
    return hmac.new(key, b'vault-path-v1\0' + path.casefold().encode('utf-8'), hashlib.sha256).hexdigest()


def owner_vault(session: Session, user_id: str, settings: Settings) -> CloudVault:
    require_enabled(settings)
    vault = session.scalar(select(CloudVault).where(CloudVault.user_id == user_id).with_for_update().execution_options(populate_existing=True))
    if vault is None:
        # The owner-only provisioning route creates the vault before pairing.
        vault = CloudVault(user_id=user_id)
        session.add(vault)
        session.flush()
    return vault


def lock_vault(session: Session, vault_id: str) -> CloudVault:
    vault = session.scalar(select(CloudVault).where(CloudVault.vault_id == vault_id).with_for_update().execution_options(populate_existing=True))
    if vault is None:
        raise VaultError('vault_unavailable', 404)
    return vault


def current_revision(session: Session, document: VaultDocument, revision: int | None = None) -> VaultRevision:
    row = session.scalar(select(VaultRevision).where(VaultRevision.document_id == document.document_id,
        VaultRevision.revision == (document.revision if revision is None else revision)))
    if row is None:
        raise VaultError('revision_not_found', 404)
    return row


def decrypt_revision(row: VaultRevision, settings: Settings) -> dict:
    require_enabled(settings)
    payload = json.loads(decrypt_secret(row.ciphertext, settings.cloud_vault_encryption_key))
    if hashlib.sha256(canonical(payload)).hexdigest() != row.checksum:
        raise VaultError('revision_integrity_failure', 500)
    return payload


def document_for(session: Session, vault_id: str, document_id: str) -> VaultDocument:
    row = session.scalar(select(VaultDocument).where(VaultDocument.document_id == document_id,
        VaultDocument.vault_id == vault_id).execution_options(populate_existing=True))
    if row is None:
        raise VaultError('document_not_found', 404)
    return row


def read_document(session: Session, vault_id: str, document_id: str, settings: Settings, revision: int | None = None):
    doc = document_for(session, vault_id, document_id)
    row = current_revision(session, doc, revision)
    payload = decrypt_revision(row, settings)
    return {'document_id': doc.document_id, 'revision': row.revision, 'checksum': row.checksum,
        'archived': row.archived, 'source': row.source, 'server_received_at': row.server_received_at.isoformat(),
        **payload, 'edit_policy': document_edit_policy(payload, row.source)}


def document_edit_policy(payload, source):
    path = payload['path']
    if path.startswith('07 Insights/Journals/'):
        return 'journal_confirmation'
    if (source == 'cloud_generated' or path.startswith(('05 Evidence/', '90 System/', '06 Reviews/Published/'))
            or re_finance_path(path)):
        return 'read_only'
    return 'editable'


def re_finance_path(path):
    return any(part.casefold() in {'finance', 'finances', 'financial ledger'} for part in path.split('/'))


def _quota(vault: CloudVault, additional: int, settings: Settings):
    if vault.stored_bytes + additional > settings.cloud_vault_storage_limit_bytes:
        raise VaultError('vault_storage_limit_uploads_paused', 413)


def _write_revision(session, vault, doc, payload, settings, source, device_id):
    path = normalize_path(payload['path'])
    content = payload['content']
    if credential_content(content,settings):raise VaultError('credential_content_not_synced',422)
    if len(content.encode('utf-8')) > settings.cloud_vault_note_limit_bytes:
        raise VaultError('note_size_limit', 413)
    digest = path_digest(path, settings)
    other = session.scalar(select(VaultDocument).where(VaultDocument.vault_id == vault.vault_id,
        VaultDocument.path_hmac == digest, VaultDocument.document_id != doc.document_id))
    if other:
        raise VaultError('path_already_exists')
    plaintext = canonical({'path': path, 'content': content})
    encrypted = encrypt_secret(plaintext, settings.cloud_vault_encryption_key)
    _quota(vault, len(encrypted), settings)
    vault.stored_bytes += len(encrypted)
    vault.sequence += 1
    doc.path_hmac, doc.revision = digest, doc.revision + 1
    doc.change_sequence, doc.updated_at = vault.sequence, utc_now()
    row = VaultRevision(document_id=doc.document_id, revision=doc.revision, ciphertext=encrypted,
        checksum=hashlib.sha256(plaintext).hexdigest(), byte_count=len(encrypted), source=source,
        device_id=device_id, archived=doc.archived)
    session.add(row)
    session.flush()
    from .event_store import queue_projection
    queue_projection(session,event_id=None,user_id=vault.user_id,target='vault_index',job_type='vault_index',
        payload={'document_id':doc.document_id},dedupe_key=f'vault-index:{doc.document_id}:{doc.revision}')
    return {'document_id': doc.document_id, 'revision': doc.revision, 'checksum': row.checksum,
        'cursor': vault.sequence, 'archived': doc.archived, 'status': 'synced'}


def mutate(session: Session, vault_id: str, device_id: str, request: Mutation, settings: Settings,
           *, source: str = 'device') -> dict:
    require_enabled(settings)
    if request.content is not None and len(request.content.encode('utf-8')) > settings.cloud_vault_note_limit_bytes:
        raise VaultError('note_size_limit',413)
    vault = lock_vault(session, vault_id)
    fingerprint = hashlib.sha256(canonical(request.model_dump())).hexdigest()
    previous = session.scalar(select(VaultOperation).where(VaultOperation.vault_id == vault_id,
        VaultOperation.device_id == device_id, VaultOperation.operation_id == request.operation_id))
    if previous:
        if not hmac.compare_digest(previous.fingerprint, fingerprint):
            raise VaultError('operation_id_reused')
        return previous.result
    if source == 'device' and request.path and (request.path.startswith(
            ('05 Evidence/', '90 System/', '06 Reviews/Published/', '07 Insights/Journals/')) or re_finance_path(request.path)):
        raise VaultError('generated_or_structured_document_read_only', 403)
    conflict = None
    if request.kind == 'create':
        if request.document_id or request.base_revision != 0 or request.path is None or request.content is None:
            raise VaultError('invalid_create', 422)
        path = normalize_path(request.path)
        existing = session.scalar(select(VaultDocument).where(VaultDocument.vault_id == vault_id,
            VaultDocument.path_hmac == path_digest(path, settings)))
        if existing:
            raise VaultError('path_already_exists')
        doc = VaultDocument(vault_id=vault_id, path_hmac=path_digest(path, settings))
        session.add(doc)
        session.flush()
        payload = {'path': path, 'content': request.content}
    else:
        doc = document_for(session, vault_id, request.document_id or '')
        payload = decrypt_revision(current_revision(session, doc), settings)
        if source == 'device':
            rule = document_edit_policy(payload, current_revision(session, doc).source)
            if rule == 'read_only':
                raise VaultError('generated_or_structured_document_read_only', 403)
            if rule == 'journal_confirmation':
                if request.kind not in {'update','resolve'} or not request.confirmed or (request.kind=='update' and request.content is None):
                    raise VaultError('journal_edit_confirmation_required', 409)
                from .journals import _safe
                if request.content is not None:_safe(request.content)
        if request.base_revision > doc.revision:
            raise VaultError('invalid_base_revision', 422)
        if request.base_revision != doc.revision:
            # Even delete/rename conflicts retain the intended operation encrypted.
            local = encrypt_secret(canonical(request.model_dump()), settings.cloud_vault_encryption_key)
            _quota(vault, len(local), settings)
            vault.stored_bytes += len(local)
            conflict = VaultConflict(vault_id=vault_id, document_id=doc.document_id, device_id=device_id,
                base_revision=request.base_revision, remote_revision=doc.revision, local_ciphertext=local)
            session.add(conflict)
            session.flush()
            result = {'status': 'conflict', 'conflict_id': conflict.conflict_id,
                'document_id': doc.document_id, 'revision': doc.revision}
        else:
            effect = request.kind
            proposed_content, proposed_path = request.content, request.path
            if request.kind == 'resolve':
                resolution_conflict = session.scalar(select(VaultConflict).where(VaultConflict.conflict_id == request.conflict_id,
                    VaultConflict.vault_id == vault_id, VaultConflict.document_id == doc.document_id))
                if resolution_conflict is None or resolution_conflict.resolved_at:
                    raise VaultError('conflict_not_open', 409)
                if not request.confirmed or not request.resolution:
                    raise VaultError('resolution_confirmation_required',422)
                if request.resolution == 'local':
                    original = json.loads(decrypt_secret(resolution_conflict.local_ciphertext,settings.cloud_vault_encryption_key))
                    effect = original['kind']
                    if effect not in ('update','rename','archive','restore'):
                        raise VaultError('merge_required',422)
                    proposed_content, proposed_path = original.get('content'), original.get('path')
                elif request.resolution == 'merged':
                    effect = 'update'
                else:
                    effect = 'keep_remote'
                resolution_conflict.resolved_at = utc_now()
            if effect == 'update':
                if proposed_content is None or doc.archived:
                    raise VaultError('invalid_update', 422)
                payload['content'] = proposed_content
            if effect == 'rename':
                if proposed_path is None:
                    raise VaultError('rename_path_required', 422)
                payload['path'] = normalize_path(proposed_path)
            if effect in ('archive', 'restore'):
                doc.archived = effect == 'archive'
            conflict = None
    if conflict is None:
        if source=='device' and payload['path'].startswith('07 Insights/Journals/'):
            from .journals import _safe
            _safe(payload['content'])
        revision_source=source
        if source=='device' and (request.kind in ('rename','archive','restore') or
            (request.kind=='resolve' and request.resolution!='merged')):
            revision_source='device_state'
        result = _write_revision(session, vault, doc, payload, settings, revision_source, device_id)
    session.add(VaultOperation(vault_id=vault_id, device_id=device_id, operation_id=request.operation_id,
        fingerprint=fingerprint, result=result))
    session.flush()
    return result


def changes(session: Session, vault_id: str, cursor: int, settings: Settings, limit: int = 100):
    require_enabled(settings)
    vault = lock_vault(session, vault_id)
    if cursor < 0 or cursor > vault.sequence:
        raise VaultError('invalid_cursor', 422)
    docs = list(session.scalars(select(VaultDocument).where(VaultDocument.vault_id == vault_id,
        VaultDocument.change_sequence > cursor).order_by(VaultDocument.change_sequence).limit(limit)))
    items = []
    for doc in docs:
        row = current_revision(session, doc)
        payload = decrypt_revision(row, settings)
        items.append({'document_id': doc.document_id, 'path': payload['path'], 'revision': doc.revision,
            'checksum': row.checksum, 'archived': doc.archived, 'cursor': doc.change_sequence,
            'source': row.source, 'server_received_at': row.server_received_at.isoformat()})
    next_cursor = docs[-1].change_sequence if docs else vault.sequence
    return {'documents': items, 'cursor': next_cursor, 'has_more': next_cursor < vault.sequence,
        'stored_bytes': vault.stored_bytes, 'storage_limit_bytes': settings.cloud_vault_storage_limit_bytes}


def new_pairing(session: Session, user_id: str, settings: Settings):
    vault = owner_vault(session, user_id, settings)
    # 128 bits of entropy avoids the guessability of short numeric PINs.
    code = secrets.token_hex(16)
    expiry = utc_now() + timedelta(minutes=10)
    session.add(VaultPairing(vault_id=vault.vault_id, code_hash=hashlib.sha256(code.encode()).hexdigest(), expires_at=expiry))
    session.flush()
    return {'code': code, 'expires_at': expiry.isoformat()}


def redeem_pairing(session: Session, code: str, label: str, settings: Settings):
    require_enabled(settings)
    row = session.scalar(select(VaultPairing).where(VaultPairing.code_hash == hashlib.sha256(code.encode()).hexdigest()).with_for_update())
    now = utc_now()
    if row is None or row.consumed_at or row.expires_at.replace(tzinfo=timezone.utc) <= now:
        raise VaultError('pairing_code_invalid_or_expired', 401)
    row.consumed_at = now
    token = secrets.token_urlsafe(32)
    device = VaultDevice(vault_id=row.vault_id, token_hash=hashlib.sha256(token.encode()).hexdigest(), label=label)
    session.add(device)
    session.flush()
    return {'token': token, 'device_id': device.device_id, 'vault_id': row.vault_id, 'contract_version': 1}


def authenticate_device(session: Session, authorization: str | None, settings: Settings):
    require_enabled(settings)
    if not authorization or not authorization.startswith('Bearer ') or len(authorization) > 256:
        raise VaultError('device_authorization_required', 401)
    token = authorization[7:]
    row = session.scalar(select(VaultDevice).where(VaultDevice.token_hash == hashlib.sha256(token.encode()).hexdigest()))
    if row is None or row.revoked_at:
        raise VaultError('device_authorization_required', 401)
    row.last_seen_at = utc_now()
    return row


def inspect_conflict(session, vault_id, conflict_id, settings):
    row = session.scalar(select(VaultConflict).where(VaultConflict.vault_id == vault_id,
        VaultConflict.conflict_id == conflict_id))
    if row is None:
        raise VaultError('conflict_not_found', 404)
    local = json.loads(decrypt_secret(row.local_ciphertext, settings.cloud_vault_encryption_key))
    return {'conflict_id': row.conflict_id, 'resolved': bool(row.resolved_at), 'local_operation': local,
        'base': read_document(session, vault_id, row.document_id, settings, row.base_revision) if row.base_revision else None,
        'remote': read_document(session, vault_id, row.document_id, settings)}
