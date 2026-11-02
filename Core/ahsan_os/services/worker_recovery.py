"""Owner-scoped queue inspection and explicit, bounded worker recovery.

No model tool can approve recovery. Production use is an operator workflow.
Original requests are never replayed, and uncertainty is never called retryable.
"""
import base64
import hashlib
import hmac
import json
from datetime import datetime, timedelta

from sqlalchemy import and_, func, or_, select

from ..models import CoachAction, Event, ProjectionOutbox, utc_now
from ..operational_time import ensure_aware
from .conversation_history import decrypt_history, encrypt_history
from .event_store import canonical_hash
from .owner_lock import lock_owner
from .permissions import policy_fingerprint


DATE_REPAIR_TARGETS = {
    '530a707f-8b3c-40d2-8e4c-e0dddd101fa3': '2026-10-17',
    'caba2f8a-4ac6-4c71-b3c9-09d181b62d38': '2026-10-17',
    '1d5361b7-a7e5-44b9-b7d0-c50b9439a3d2': '2026-10-17',
    '491e9dfe-5efd-4d2f-92b8-ee4635889085': '2026-10-18',
}
DATE_REPAIR_HOLDS = frozenset(DATE_REPAIR_TARGETS)
MAX_BATCH = 25


def date_repairs_pending(session, settings):
    rows = session.scalars(select(Event).where(Event.user_id == settings.user_id,
        Event.event_id.in_(DATE_REPAIR_HOLDS)))
    return any(str(row.operational_date) != DATE_REPAIR_TARGETS[row.event_id] for row in rows)


def owned_scope(settings):
    # Same owner evidence as the public inventory; no model-provided owner scope.
    events = select(Event.event_id).where(Event.user_id == settings.user_id)
    return or_(and_(ProjectionOutbox.user_id == settings.user_id,
            or_(ProjectionOutbox.event_id.is_(None), ProjectionOutbox.event_id.in_(events))),
        and_(ProjectionOutbox.user_id.is_(None), ProjectionOutbox.event_id.in_(
            select(Event.event_id).where(Event.user_id == settings.user_id))))


def stamp(value):
    return ensure_aware(value).isoformat() if value else None


def runtime_fingerprint(settings):
    return canonical_hash({name: getattr(settings, name) for name in (
        'google_sheet_id', 'google_calendar_id', 'operational_timezone', 'reporting_timezone',
        'calendar_day_effective_at', 'cloud_vault_enabled', 'cloud_vault_materialization_enabled',
        'cloud_vault_key_id', 'openai_model', 'openai_monthly_hard_ceiling_usd')})


def job_fingerprint(job, session):
    value = {k: stamp(getattr(job, k)) if k in {
        'available_at', 'locked_at', 'created_at', 'completed_at'} else getattr(job, k)
        for k in ('job_id', 'user_id', 'event_id', 'target', 'job_type', 'status',
                  'attempts', 'available_at', 'locked_at', 'created_at', 'completed_at',
                  'last_error', 'dedupe_key', 'payload')}
    if job.event_id:
        event = session.get(Event, job.event_id)
        value['event'] = {'payload': event.payload, 'date': str(event.operational_date),
                          'occurred_at': stamp(event.occurred_at_utc),
                          'privacy': event.privacy_class} if event else None
    return canonical_hash(value)


def classify(job, now=None):
    now = ensure_aware(now or utc_now())
    if job.status in {'completed', 'cancelled'}:
        return 'already_completed'
    if job.event_id in DATE_REPAIR_HOLDS:
        return 'requires_review'
    if job.last_error == 'delivery_unknown' or (
            job.status == 'processing' and job.target in {'telegram', 'workspace_document'}):
        return 'uncertain'
    if job.last_error in {'calendar_conflict', 'revision_conflict'}:
        return 'conflicting'
    if job.status != 'pending' or job.locked_at:
        return 'requires_review'
    if job.payload.get('routine_notification'):
        try:
            expiry = datetime.fromisoformat(job.payload['expires_at'])
            if expiry.tzinfo and ensure_aware(expiry) <= now:
                return 'expired'
        except (KeyError, TypeError, ValueError):
            pass
        return 'requires_review'
    if job.last_error:
        return 'requires_review'
    if job.target in {'dashboard', 'obsidian', 'sheets', 'vault_index'}:
        return 'safe_to_resume'
    return 'requires_review'


def metadata(job, session):
    import re
    error = job.last_error
    return {'job_id': job.job_id, 'event_id': job.event_id, 'target': job.target,
        'status': job.status, 'attempts': job.attempts,
        'error_category': error if error and re.fullmatch(r'[A-Za-z0-9_]{1,80}', error) else None,
        'created_at': stamp(job.created_at), 'available_at': stamp(job.available_at),
        'retryable': classify(job) == 'safe_to_resume',
        'recovery_disposition': classify(job), 'state_fingerprint': job_fingerprint(job, session)}


def _sign(settings, body):
    return hmac.new(settings.core_service_secret.encode(),
        b'worker-inventory-v1:' + body, hashlib.sha256).digest()


def inventory(session, settings, *, limit=50, cursor=None, include_terminal=False):
    if not 1 <= limit <= 100:
        raise ValueError('Invalid inventory limit')
    now = utc_now()
    watermark, position, expiry = now, None, now + timedelta(minutes=30)
    if cursor:
        try:
            raw = base64.urlsafe_b64decode(cursor)
            signature, body = raw[:32], raw[32:]
            data = json.loads(body)
            if (not hmac.compare_digest(signature, _sign(settings, body)) or
                    data['owner'] != settings.user_id or
                    data['include_terminal'] != include_terminal):
                raise ValueError()
            watermark = datetime.fromisoformat(data['through'])
            expiry = datetime.fromisoformat(data['expires_at'])
            position = data['position']
            if not watermark.tzinfo or not expiry.tzinfo or expiry < now:
                raise ValueError()
        except Exception:
            raise ValueError('Invalid or expired inventory cursor') from None
    scope = [owned_scope(settings), ProjectionOutbox.created_at <= watermark]
    if not include_terminal:
        scope.append(ProjectionOutbox.status.not_in(['completed', 'cancelled']))
    groups = session.execute(select(ProjectionOutbox.target, ProjectionOutbox.status, func.count())
        .where(*scope).group_by(ProjectionOutbox.target, ProjectionOutbox.status)).all()
    if position:
        at, identity = position
        at = datetime.fromisoformat(at)
        scope.append(or_(ProjectionOutbox.created_at < at,
            and_(ProjectionOutbox.created_at == at, ProjectionOutbox.job_id > identity)))
    rows = list(session.scalars(select(ProjectionOutbox).where(*scope)
        .order_by(ProjectionOutbox.created_at.desc(), ProjectionOutbox.job_id).limit(limit + 1)))
    more, rows = len(rows) > limit, rows[:limit]
    next_cursor = None
    if more:
        body = json.dumps({'owner': settings.user_id, 'include_terminal': include_terminal,
            'through': stamp(watermark), 'expires_at': stamp(expiry),
            'position': [stamp(rows[-1].created_at), rows[-1].job_id]},
            sort_keys=True, separators=(',', ':')).encode()
        next_cursor = base64.urlsafe_b64encode(_sign(settings, body) + body).decode()
    return {'jobs': [metadata(row, session) for row in rows], 'limit': limit,
        'possibly_truncated': more, 'next_cursor': next_cursor, 'through': stamp(watermark),
        'summary': [{'target': t, 'status': s, 'count': n} for t, s, n in groups],
        'notice': 'Creation watermark is frozen; current states may change. Recheck fingerprints before approval.'}


def draft(session, settings, job_ids):
    """Read-only manifest creation; caller stores only the encrypted export."""
    if not 1 <= len(job_ids) <= MAX_BATCH or len(set(job_ids)) != len(job_ids):
        raise ValueError('Select 1–25 distinct jobs')
    rows = list(session.scalars(select(ProjectionOutbox).where(
        owned_scope(settings), ProjectionOutbox.job_id.in_(job_ids))))
    if len(rows) != len(job_ids):
        raise ValueError('Recovery target unavailable')
    rows.sort(key=lambda r: r.job_id)
    now = utc_now()
    from .conversation_contract import BUILD
    body = {'version': 1, 'owner': settings.user_id, 'created_at': stamp(now),
        'expires_at': stamp(now + timedelta(hours=24)),
        'build': BUILD, 'runtime_fingerprint': runtime_fingerprint(settings),
        'policy_fingerprint': policy_fingerprint(session, settings),
        'jobs': [{'job_id': r.job_id, 'fingerprint': job_fingerprint(r, session),
                  'disposition': classify(r, now)} for r in rows]}
    fingerprint = canonical_hash(body)
    encrypted = encrypt_history(json.dumps({'manifest': body, 'fingerprint': fingerprint}).encode(),
        settings, purpose='worker_recovery')
    return encrypted, fingerprint, body


def approve(session, settings, encrypted, expected_fingerprint):
    """Trusted operator only, after exact production approval; no HTTP/model tool."""
    lock_owner(session, settings.user_id)
    data = json.loads(decrypt_history(encrypted, settings, purpose='worker_recovery'))
    body = data['manifest']
    if (data['fingerprint'] != expected_fingerprint or canonical_hash(body) != expected_fingerprint or
            body['owner'] != settings.user_id or body.get('version') != 1):
        raise ValueError('Recovery manifest mismatch')
    existing = session.scalar(select(CoachAction).where(CoachAction.user_id == settings.user_id,
        CoachAction.idempotency_key == 'worker-recovery:' + expected_fingerprint))
    if existing:
        return existing
    _validate(session, settings, body, {})
    action = CoachAction(user_id=settings.user_id, action_type='worker_recovery', status='confirmed',
        confirmed_at=utc_now(), idempotency_key='worker-recovery:' + expected_fingerprint,
        proposal={'fingerprint': expected_fingerprint,
                  'ciphertext': base64.b64encode(encrypted).decode(), 'progress': {}})
    session.add(action)
    session.flush()
    return action


def _validate(session, settings, body, progress):
    from .conversation_contract import BUILD
    if (body['owner'] != settings.user_id or datetime.fromisoformat(body['expires_at']) <= utc_now() or
            body.get('build') != BUILD or body.get('runtime_fingerprint') != runtime_fingerprint(settings) or
            body['policy_fingerprint'] != policy_fingerprint(session, settings) or
            not 1 <= len(body['jobs']) <= MAX_BATCH or
            len({j['job_id'] for j in body['jobs']}) != len(body['jobs'])):
        raise ValueError('Recovery approval expired or changed')
    for item in body['jobs']:
        if item['job_id'] in progress:
            continue
        job = session.scalar(select(ProjectionOutbox).where(owned_scope(settings),
            ProjectionOutbox.job_id == item['job_id']).with_for_update())
        if (not job or job_fingerprint(job, session) != item['fingerprint'] or
                item['disposition'] not in {'safe_to_resume', 'expired', 'already_completed'} or
                classify(job) != item['disposition']):
            raise ValueError('Recovery target changed or requires review')


def authorized(session, settings):
    action = session.scalar(select(CoachAction).where(CoachAction.user_id == settings.user_id,
        CoachAction.action_id == settings.worker_recovery_action_id,
        CoachAction.action_type == 'worker_recovery').with_for_update())
    if (not action or action.status not in {'confirmed', 'completed'} or
            action.proposal['fingerprint'] != settings.worker_recovery_fingerprint):
        raise ValueError('Exact worker recovery approval required')
    data = json.loads(decrypt_history(base64.b64decode(action.proposal['ciphertext']), settings,
        purpose='worker_recovery'))
    body = data['manifest']
    if canonical_hash(body) != settings.worker_recovery_fingerprint:
        raise ValueError('Recovery manifest changed')
    progress = action.proposal.get('progress', {})
    if action.status == 'completed':
        return action, []
    _validate(session, settings, body, progress)
    if any(state == 'processing' for state in progress.values()):
        raise ValueError('Interrupted recovery requires review before resuming')
    return action, [i['job_id'] for i in body['jobs'] if i['job_id'] not in progress]


def progress(action, job_id, state):
    values = {**action.proposal.get('progress', {}), job_id: state}
    action.proposal = {**action.proposal, 'progress': values}
    if state == 'failed':
        action.status = 'blocked'
    elif state == 'completed':
        # Full identity set is encrypted; successful finalization is checked on next tick.
        action.status = 'confirmed'


def heartbeat(session, settings):
    from .connections import record_connection
    from .conversation_contract import BUILD
    action = session.get(CoachAction, settings.worker_recovery_action_id) if settings.worker_recovery_action_id else None
    owned = action and action.user_id == settings.user_id and action.action_type == 'worker_recovery'
    counts = {}
    if owned:
        from collections import Counter
        counts = dict(Counter(action.proposal.get('progress', {}).values()))
    return record_connection(session, 'cloud_worker', status='healthy', success=True,
        details={'build': BUILD, 'contract_version': 4,
                 'execution_mode': settings.worker_execution_mode,
                 'queue_processing_enabled': False if settings.worker_execution_mode == 'observe' else None,
                 'recovery_state': action.status if owned else 'unavailable',
                 'recovery_progress': counts,
                 'maintenance_enabled': False})


def main():
    import argparse
    from pathlib import Path
    parser = argparse.ArgumentParser(description='Trusted operator recovery approval; unavailable to model tools')
    parser.add_argument('operation', choices=['approve'])
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--fingerprint', required=True)
    parser.add_argument('--production-approved', action='store_true', required=True)
    args = parser.parse_args()
    if args.manifest.stat().st_size > 100_000:
        raise ValueError('Recovery manifest exceeds bound')
    from ..settings import get_settings
    from ..database import SessionLocal
    with SessionLocal() as session:
        action = approve(session, get_settings(), args.manifest.read_bytes(), args.fingerprint)
        session.commit()
        print(json.dumps({'recovery_action_id': action.action_id, 'fingerprint': args.fingerprint,
                          'state': action.status, 'worker_started': False}))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(json.dumps({'operator_action_failed': True, 'category': type(exc).__name__}))
        raise SystemExit(1) from None
