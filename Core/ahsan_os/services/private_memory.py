"""Encrypted private recall storage.

This module is intentionally small and boring: it keeps the cloud index useful
without turning private notes into a normal searchable database.  Search is a
bounded candidate lookup followed by in-memory decryption and token scoring.
The caller must explicitly opt into private recall before invoking it.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from datetime import date, datetime, timezone, timedelta, time
from zoneinfo import ZoneInfo
from typing import Any

from sqlalchemy import select, or_
from sqlalchemy.orm import Session

from ..crypto import decrypt_secret, encrypt_secret
from ..models import EncryptedEnvelope, PrivateMemoryDocument, TelegramRecallAudit, new_id, utc_now
from ..settings import Settings


_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_'-]{1,63}", re.IGNORECASE)
_MAX_DOCUMENT_CHARS = 120_000
_MAX_RESULTS = 12
_MAX_EXCERPT_CHARS = 1_600


class PrivateMemoryUnavailable(RuntimeError):
    """Raised when private recall has not been configured safely."""


def private_memory_available(settings: Settings) -> bool:
    return bool(settings.private_recall_enabled and settings.private_index_encryption_key)


def _key_bytes(settings: Settings) -> bytes:
    if not private_memory_available(settings):
        raise PrivateMemoryUnavailable("private recall is not configured")
    try:
        raw = base64.urlsafe_b64decode(settings.private_index_encryption_key.encode("ascii"))
        if len(raw) != 32:
            raise ValueError("wrong key length")
        return raw
    except Exception as exc:  # pragma: no cover - configuration failure
        raise PrivateMemoryUnavailable("private recall key is invalid") from exc


def _token_digest(settings: Settings, token: str) -> str:
    key = hashlib.sha256(_key_bytes(settings) + b":search-token-v1").digest()
    return hmac.new(key, token.encode("utf-8"), hashlib.sha256).hexdigest()


def _tokens(text: str) -> list[str]:
    return sorted(set(match.group(0).lower() for match in _TOKEN_RE.finditer(text)))


def _token_hmacs(settings: Settings, text: str) -> list[str]:
    return [_token_digest(settings, token) for token in _tokens(text)]


def _checksum(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _safe_dt(value: datetime | str | None) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif value:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    else:
        parsed = utc_now()
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def upsert_private_document(
    session: Session,
    settings: Settings,
    *,
    document_id: str,
    source: str,
    content: str,
    revision: int = 1,
    checksum: str | None = None,
    source_path_hash: str | None = None,
    source_event_id: str | None = None,
    document_type: str = "note",
    occurred_at: datetime | str | None = None,
    source_created_at: datetime | str | None = None,
) -> tuple[PrivateMemoryDocument, bool]:
    """Encrypt and upsert one private document without persisting plaintext."""
    from .message_channel import source_name
    source=source_name(source)
    _key_bytes(settings)
    if not document_id or len(document_id) > 256:
        raise ValueError("invalid private document id")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("private document content is empty")
    if len(content) > _MAX_DOCUMENT_CHARS:
        raise ValueError("private document is too large")
    revision = int(revision)
    if revision < 1:
        raise ValueError("private document revision must be positive")
    digest = checksum or _checksum(content)
    if digest != _checksum(content):
        raise ValueError("private document checksum mismatch")

    existing = session.scalar(
        select(PrivateMemoryDocument).where(
            PrivateMemoryDocument.user_id == settings.user_id,
            PrivateMemoryDocument.document_id == document_id,
        )
    )
    if existing:
        if existing.deleted_at:
            raise ValueError('Archived private document requires explicit restoration')
        if revision < existing.revision:
            raise ValueError("stale private document revision")
        if revision == existing.revision:
            if existing.checksum == digest:
                return existing, False
            raise ValueError("private document revision conflict")

    ciphertext = encrypt_secret(content.encode("utf-8"), settings.private_index_encryption_key)
    now = utc_now()
    values = {
        "source": source[:64],
        "source_event_id": source_event_id,
        "document_type": document_type[:64],
        "revision": revision,
        "checksum": digest,
        "source_path_hash": source_path_hash,
        "ciphertext": ciphertext,
        "token_hmacs": _token_hmacs(settings, content),
        "occurred_at_utc": _safe_dt(occurred_at),
        "source_created_at_utc": _safe_dt(source_created_at) if source_created_at else None,
        "last_synced_at": now,
        "privacy_class": "local_only" if source == "obsidian" else "sensitive",
        "deleted_at": None,
        "updated_at": now,
    }
    if existing:
        for key, value in values.items():
            setattr(existing, key, value)
        session.flush()
        return existing, True
    row = PrivateMemoryDocument(
        memory_id=new_id(),
        user_id=settings.user_id,
        document_id=document_id,
        created_at=now,
        **values,
    )
    session.add(row)
    session.flush()
    return row, True


def _decrypt(row: PrivateMemoryDocument, settings: Settings) -> str:
    try:
        return decrypt_secret(row.ciphertext, settings.private_index_encryption_key).decode("utf-8")
    except Exception as exc:
        raise PrivateMemoryUnavailable("private index could not be decrypted") from exc


def _excerpt(content: str, query: str) -> str:
    compact = content.strip()
    terms = _tokens(query)
    if not terms:
        return compact[:_MAX_EXCERPT_CHARS]
    lowered = compact.lower()
    positions = [lowered.find(term) for term in terms if lowered.find(term) >= 0]
    if not positions:
        return compact[:_MAX_EXCERPT_CHARS]
    center = min(positions)
    start = max(0, center - 300)
    return compact[start : start + _MAX_EXCERPT_CHARS]


def search_private_memory(
    session: Session,
    settings: Settings,
    *,
    query: str,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 8,
) -> dict[str, Any]:
    """Search private memory only after an explicit caller authorization."""

    _key_bytes(settings)
    limit = max(1, min(int(limit), _MAX_RESULTS))
    stmt = select(PrivateMemoryDocument).where(
        PrivateMemoryDocument.user_id == settings.user_id,
        PrivateMemoryDocument.deleted_at.is_(None),
        ~((PrivateMemoryDocument.source.in_(['telegram','discord'])) & (PrivateMemoryDocument.privacy_class=='local_only')),
    )
    if settings.cloud_vault_materialization_enabled:
        # Keep legacy indexes intact for rollback, but do not return two copies
        # of the same migrated Obsidian body after the cloud writer takes over.
        stmt = stmt.where(or_(PrivateMemoryDocument.source != 'obsidian',
            PrivateMemoryDocument.document_id.startswith('cloud-vault:')))
    # Callers pass operational dates, not UTC calendar dates. Before 06:00
    # Karachi, a newly uploaded note belongs to the previous operational day.
    from ..models import Profile
    from ..operational_time import active_timezone
    profile=session.get(Profile,settings.user_id)
    zone=ZoneInfo(active_timezone(settings.operational_timezone,
        profile.travel_timezone if profile else None,profile.travel_until if profile else None))
    from ..time_policy import day_bounds
    if date_from:
        start=day_bounds(date_from,str(zone),settings)[0]
        stmt = stmt.where(PrivateMemoryDocument.occurred_at_utc >= start)
    if date_to:
        end=day_bounds(date_to,str(zone),settings)[1]
        stmt = stmt.where(PrivateMemoryDocument.occurred_at_utc < end)
    stopwords = {'what','did','have','the','my','about','write','wrote','say','said','notes','note','private','recall','find','search','show','me','for','and','with','this','that','from'}
    terms = [token for token in _tokens(query) if token not in stopwords]
    wanted = {_token_digest(settings,token) for token in terms}
    metadata = stmt.with_only_columns(PrivateMemoryDocument.memory_id, PrivateMemoryDocument.token_hmacs,
        PrivateMemoryDocument.occurred_at_utc, PrivateMemoryDocument.last_synced_at).order_by(
        PrivateMemoryDocument.occurred_at_utc.desc(),PrivateMemoryDocument.memory_id).limit(50001)
    candidates = []
    scanned = 0
    latest_sync = None
    for memory_id,tokens,occurred,synced in session.execute(metadata):
        scanned += 1
        latest_sync = max(latest_sync,synced) if latest_sync else synced
        overlap = len(wanted & set(tokens or []))
        if wanted and not overlap:
            continue
        candidates.append((overlap,occurred.timestamp(),memory_id))
    candidates.sort(reverse=True)
    selected = []
    for overlap,_,memory_id in candidates[:limit]:
        row = session.get(PrivateMemoryDocument,memory_id)
        selected.append((overlap,row.occurred_at_utc.timestamp(),row,_decrypt(row,settings)))
    return {
        "results": [
            {
                "memory_id": row.memory_id,
                "document_id": row.document_id,
                "source": row.source,
                "document_type": row.document_type,
                "occurred_at": row.occurred_at_utc.isoformat(),
                "last_synced_at": row.last_synced_at.isoformat(),
                "date_provenance": "claimed_note_date" if row.document_id.startswith('cloud-vault:') else "source_recorded",
                "source_received_at": row.source_created_at_utc.isoformat() if row.source_created_at_utc else None,
                "revision": row.revision,
                "checksum": row.checksum,
                "excerpt": _excerpt(content, query),
                "score": overlap,
            }
            for overlap, _, row, content in selected
        ],
        "last_sync": latest_sync.isoformat() if latest_sync else None,
        "candidate_count": len(candidates), 'metadata_scanned':scanned,
        'truncated':scanned>50000,
        "coverage": "bounded_index_snapshot" if scanned>50000 else "indexed_snapshot" if scanned else "no_indexed_memory",
    }


def read_confirmed_save(session: Session, settings: Settings, document_id: str, revision=None):
    """Full existing receipt-linked memory snapshot, never a fabricated vault note."""
    from .permissions import require
    from .connector_errors import ConnectorError
    require(session,settings,'read_records');_key_bytes(settings)
    if not re.fullmatch(r'confirmed-save:(?:[a-f0-9]{32}|[a-f0-9-]{36})',document_id):
        raise ConnectorError('record_unavailable','private_memory_read')
    row=session.scalar(select(PrivateMemoryDocument).where(
        PrivateMemoryDocument.user_id==settings.user_id,PrivateMemoryDocument.document_id==document_id,
        PrivateMemoryDocument.source.in_(['telegram','discord']),PrivateMemoryDocument.document_type=='telegram_memory',
        PrivateMemoryDocument.privacy_class!='local_only',PrivateMemoryDocument.deleted_at.is_(None)))
    if row is None or revision is not None and revision!=row.revision:
        raise ConnectorError('record_unavailable','private_memory_read')
    content=_decrypt(row,settings)
    if _checksum(content)!=row.checksum:raise ConnectorError('record_unavailable','private_memory_read')
    return {'document_id':row.document_id,'memory_id':row.memory_id,'revision':row.revision,
        'checksum':row.checksum,'content':content,'source':row.source,'document_type':row.document_type,
        'occurred_at':row.occurred_at_utc.isoformat(),'source_received_at':row.source_created_at_utc.isoformat() if row.source_created_at_utc else None,
        'state':'retained_encrypted_snapshot','storage_kind':'private_memory','scope':'owner_private_workspace',
        'registered_journal':False,'external_delivery_state':'not_asserted','device_state':'not_asserted',
        'notice':'Exact retained confirmed-save memory, not a vault document or registered journal. No migration or duplicate created.'}


def delete_private_document(session: Session, settings: Settings, document_id: str) -> bool:
    row = session.scalar(
        select(PrivateMemoryDocument).where(
            PrivateMemoryDocument.user_id == settings.user_id,
            PrivateMemoryDocument.document_id == document_id,
        )
    )
    if row is None:
        # A pending sensitive Telegram envelope may exist even before it has
        # been indexed.  Purging it is still useful and remains content-free.
        envelopes = list(
            session.scalars(
                select(EncryptedEnvelope).where(
                    EncryptedEnvelope.user_id == settings.user_id,
                    EncryptedEnvelope.source_event_id == document_id,
                )
            )
        )
        for envelope in envelopes:
            session.delete(envelope)
        session.flush()
        return bool(envelopes)
    session.delete(row)
    envelopes = list(
        session.scalars(
            select(EncryptedEnvelope).where(
                EncryptedEnvelope.user_id == settings.user_id,
                EncryptedEnvelope.source_event_id == document_id,
            )
        )
    )
    for envelope in envelopes:
        session.delete(envelope)
    session.flush()
    return True


def record_recall_audit(
    session: Session,
    settings: Settings,
    *,
    source_event_id: str,
    query: str,
    tools_used: list[str],
    private_context_used: bool,
    response: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> tuple[TelegramRecallAudit, bool]:
    existing = session.scalar(
        select(TelegramRecallAudit).where(
            TelegramRecallAudit.user_id == settings.user_id,
            TelegramRecallAudit.source_event_id == source_event_id,
        )
    )
    if existing:
        return existing, False
    row = TelegramRecallAudit(
        user_id=settings.user_id,
        source_event_id=source_event_id,
        query_hash=hashlib.sha256(query.encode("utf-8")).hexdigest(),
        response_hash=hashlib.sha256(response.encode("utf-8")).hexdigest() if response else None,
        tools_used=sorted(set(tools_used)),
        private_context_used=private_context_used,
        date_from=date_from,
        date_to=date_to,
    )
    session.add(row)
    session.flush()
    return row, True
