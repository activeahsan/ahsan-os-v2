from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from ..models import ConnectionStatus, utc_now
from ..operational_time import ensure_aware

def effective_connection_status(row, now=None):
    if row.manual_intervention_required or row.status in ('requires_authorization','error','offline'):
        return row.status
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


def active_connection_snapshots(rows, settings):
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

