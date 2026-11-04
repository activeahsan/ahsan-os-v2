from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from ..models import ConnectionStatus, utc_now
from ..operational_time import ensure_aware

def effective_connection_status(row, now=None):
    if row.manual_intervention_required or row.status in ('requires_authorization','error','offline'):
        return row.status
    check=(row.details or {}).get('access_checked_at')
    if row.integration=='google_drive' and check:
        from datetime import datetime
        if row.details.get('access_readable') and ((now or utc_now())-ensure_aware(datetime.fromisoformat(check))).total_seconds()<86400:
            return 'connected'
    if row.last_success_at is None:
        return 'configured' if row.status!='unknown' else 'unknown'
    age=((now or utc_now())-ensure_aware(row.last_success_at)).total_seconds()
    threshold=300 if row.integration in ('windows_worker','cloud_worker') else 86400
    if age>threshold:
        return 'offline' if row.integration in ('windows_worker','cloud_worker') else 'stale'
    return row.status


def connection_snapshot(row, settings):
    """Runtime-aware display; historical receipts stay untouched."""
    retired = row.integration in {'windows_worker','obsidian'} or (
        row.integration=='telegram' and settings.notification_channel!='telegram')
    return {'integration':row.integration,'status':'disabled' if retired else effective_connection_status(row),
        'last_attempt_at':row.last_attempt_at.isoformat() if row.last_attempt_at else None,
        'last_success_at':row.last_success_at.isoformat() if row.last_success_at else None,
        'failure_category':None if retired else row.failure_category,
        'manual_intervention_required':False if retired else row.manual_intervention_required,
        'details':{**row.details,**({'retired':True,'reason':'Replaced by desktop Core/Discord; retained history, not an active sync dependency.'} if retired else {})}}


def vault_readiness_snapshot(session, settings, snapshot):
    """Storage readiness is not the age of a write or a device-sync receipt.

    This is a read-only, owner-scoped check of configuration, quota and the
    latest current revision's authenticated ciphertext. Never manufacture a
    successful write timestamp or device acknowledgement.
    """
    from sqlalchemy import select
    from ..vault_models import CloudVault, VaultDocument, VaultRevision
    from .cloud_vault import VaultError, decrypt_revision, require_enabled

    snapshot = {**snapshot, 'details': {**snapshot['details'],
        'storage_location': 'desktop_database',
        'readiness_checked_at': utc_now().isoformat(),
        'last_write_at': snapshot['last_success_at'],
        'device_sync_verified': False}}
    try:
        require_enabled(settings)
        vault = session.scalar(select(CloudVault).where(CloudVault.user_id == settings.user_id))
        if vault is None:
            raise VaultError('vault_not_provisioned', 503)
        if vault.stored_bytes >= settings.cloud_vault_storage_limit_bytes:
            raise VaultError('vault_storage_limit_uploads_paused', 413)
        latest = session.scalar(select(VaultRevision).join(VaultDocument,
            VaultRevision.document_id == VaultDocument.document_id).where(
            VaultDocument.vault_id == vault.vault_id,
            VaultRevision.revision == VaultDocument.revision).order_by(
            VaultRevision.server_received_at.desc(), VaultRevision.revision_id).limit(1))
        if latest is not None:
            decrypt_revision(latest, settings)
        snapshot['details'].update(storage_readable=True,
            latest_revision_checked=latest is not None,
            stored_bytes=vault.stored_bytes,
            storage_limit_bytes=settings.cloud_vault_storage_limit_bytes,
            latest_revision_at=latest.server_received_at.isoformat() if latest else None)
        # Preserve unrelated operational errors; a read does not prove that a
        # failed write, queue or device problem has been repaired.
        if not snapshot['manual_intervention_required'] and not snapshot['failure_category']:
            snapshot['status'] = 'healthy'
    except VaultError as exc:
        snapshot.update(status='error', failure_category=exc.code, manual_intervention_required=True)
        snapshot['details']['storage_readable'] = False
    except Exception:
        snapshot.update(status='error', failure_category='vault_readiness_unavailable', manual_intervention_required=True)
        snapshot['details']['storage_readable'] = False
    return snapshot


def active_connection_snapshots(rows, settings, session=None):
    """Hide retired display entries without changing durable connection history.

    PulsHealth is replaced only after an accepted HealthySync upload actually
    supplies the Apple Health projection. Configuration alone is not migration.
    Active authorization errors must remain visible.
    """
    rows = list(rows)
    indexed = {row.integration: row for row in rows}
    healthy = indexed.get('healthysync')
    apple = indexed.get('apple_health')
    replaced_health = bool(healthy is not None and healthy.last_success_at is not None
        and apple is not None and (apple.details or {}).get('transport') == 'healthysync')
    snapshots = []
    for row in rows:
        snapshot = connection_snapshot(row, settings)
        if snapshot['details'].get('retired'):
            continue
        if row.integration == 'pulshealth' and replaced_health:
            continue
        if row.integration == 'cloud_vault' and session is not None:
            snapshot = vault_readiness_snapshot(session, settings, snapshot)
        snapshots.append(snapshot)
    return snapshots


def record_connection(
    session: Session,
    integration: str,
    *,
    status: str,
    success: bool = False,
    failure_category: str | None = None,
    manual_intervention_required: bool = False,
    details: dict[str, Any] | None = None,
) -> ConnectionStatus:
    row = session.get(ConnectionStatus, integration)
    if row is None:
        row = ConnectionStatus(integration=integration, status=status)
        session.add(row)
    row.status = status
    row.last_attempt_at = utc_now()
    if success:
        row.last_success_at = utc_now()
    row.failure_category = failure_category
    row.manual_intervention_required = manual_intervention_required
    if details is not None:
        row.details = details
    row.updated_at = utc_now()
    session.flush()
    return row

