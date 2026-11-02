"""Opt-in diagnostic collection. No model calls, action execution or plaintext logs.

Collection is NOT contextual review. Packets retain encrypted source material for
an authorized reviewer; the public summary contains only allowlisted metadata.
"""
import base64
import hashlib
import hmac
import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select, func, or_, and_

from ..models import Conversation, Event, CoachAction, ProjectionOutbox, JobRun, utc_now
from ..operational_time import ensure_aware
from .conversation_history import encrypt_history

MAX_TURNS = 500
MAX_BYTES = 10 * 1024 * 1024
ELIGIBLE = {'non_sensitive', 'sensitive'}


def token(settings, value):
    return hmac.new(settings.core_service_secret.encode(),
                    ('diagnostic:' + settings.user_id + ':' + value).encode(), hashlib.sha256).hexdigest()[:24]


def _cursor(settings, position, through):
    body = json.dumps({'owner': settings.user_id, 'position': position, 'through': through,
                       'version': 1}, sort_keys=True, separators=(',', ':')).encode()
    signature = hmac.new(settings.core_service_secret.encode(), body, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(signature + body).decode()


def read_cursor(settings, cursor):
    try:
        raw = base64.urlsafe_b64decode(cursor)
        signature, body = raw[:32], raw[32:]
        expected = hmac.new(settings.core_service_secret.encode(), body, hashlib.sha256).digest()
        value = json.loads(body)
        if not hmac.compare_digest(signature, expected) or value['owner'] != settings.user_id or value['version'] != 1:
            raise ValueError()
        stamp, identity = value['position']
        if not isinstance(identity, str) or not datetime.fromisoformat(stamp).tzinfo:
            raise ValueError()
        if not datetime.fromisoformat(value['through']).tzinfo:
            raise ValueError()
        return value
    except Exception:
        raise ValueError('Invalid diagnostic cursor') from None


def safe_label(value):
    # No private/provider free text, even if it happens to resemble an identifier.
    allowed = {'pending', 'processing', 'completed', 'cancelled', 'blocked', 'failed', 'proposed',
               'draft', 'superseded', 'expired', 'retained', 'scheduled', 'queued', 'suppressed', 'deferred', 'telegram', 'telegram_inbound',
               'sheets', 'calendar', 'obsidian', 'vault_index', 'authorization_required',
               'permission_denied', 'delivery_unknown', 'HTTPException', 'RuntimeError',
               'TimeoutError', 'quota_limited', 'calendar_conflict', 'healthy', 'stale', 'error',
               'requires_authorization', 'requires_review', 'offline', 'connected'}
    return value if value in allowed else 'other'


def _row(row, names):
    return {name: getattr(row, name) for name in names}


def collect_page(session, settings, *, cursor=None, since=None, through=None, limit=MAX_TURNS,
                 byte_limit=MAX_BYTES, refresh_window=False):
    """Read-only, stable keyset page; owner is configuration, never a request field."""
    if not 1 <= limit <= MAX_TURNS or not 1 <= byte_limit <= MAX_BYTES:
        raise ValueError('Invalid diagnostic bounds')
    bound = read_cursor(settings, cursor) if cursor else None
    through = (ensure_aware(datetime.fromisoformat(bound['through'])) if bound and not refresh_window
               else ensure_aware(through or utc_now()))
    since = ensure_aware(since or datetime(2026, 10, 15, 12, 58, tzinfo=timezone.utc))
    # Exclude both row-level and linked-event local-only/aggregate-only content.
    scope = [Conversation.user_id == settings.user_id, Conversation.source == 'telegram',
             Conversation.role == 'user', Conversation.privacy_class.in_(ELIGIBLE),
             or_(Conversation.event_id.is_(None), Conversation.event_id.in_(select(Event.event_id).where(
                 Event.user_id == settings.user_id, Event.privacy_class.in_(ELIGIBLE)))),
             Conversation.created_at <= through, Conversation.created_at >= since]
    if bound:
        stamp, identity = bound['position']
        stamp = datetime.fromisoformat(stamp)
        scope.append(or_(Conversation.created_at > stamp,
                         and_(Conversation.created_at == stamp, Conversation.conversation_id > identity)))
    users = list(session.scalars(select(Conversation).where(*scope)
        .order_by(Conversation.created_at, Conversation.conversation_id).limit(limit + 1)))
    total = session.scalar(select(func.count()).select_from(Conversation).where(*scope)) or 0
    sources = [r.source_event_id for r in users[:limit]]
    # Surrounding context is bounded and encrypted, not a second unbounded export.
    neighbors = []
    if users:
        base = [Conversation.user_id == settings.user_id, Conversation.source == 'telegram',
                Conversation.role == 'user', Conversation.privacy_class.in_(ELIGIBLE),
                or_(Conversation.event_id.is_(None), Conversation.event_id.in_(select(Event.event_id).where(
                    Event.user_id == settings.user_id, Event.privacy_class.in_(ELIGIBLE)))), Conversation.created_at <= through]
        neighbors += list(session.scalars(select(Conversation).where(*base, Conversation.created_at < users[0].created_at)
            .order_by(Conversation.created_at.desc()).limit(2)))
        neighbors += list(session.scalars(select(Conversation).where(*base, Conversation.created_at > users[min(limit, len(users))-1].created_at)
            .order_by(Conversation.created_at).limit(2)))
    source_ids = list(set(sources + [n.source_event_id for n in neighbors]))
    rows = list(session.scalars(select(Conversation).where(Conversation.user_id == settings.user_id,
        Conversation.source == 'telegram', Conversation.source_event_id.in_(source_ids),
        Conversation.created_at <= through, Conversation.privacy_class.in_(ELIGIBLE),
        or_(Conversation.event_id.is_(None), Conversation.event_id.in_(select(Event.event_id).where(
            Event.user_id == settings.user_id, Event.privacy_class.in_(ELIGIBLE)))))
        .order_by(Conversation.created_at, Conversation.conversation_id)))
    action_keys = source_ids + ['dialogue:' + hashlib.sha256(s.encode()).hexdigest() for s in source_ids]
    action_keys += ['operation-result:'+s for s in source_ids]+['selection:'+s for s in source_ids]
    actions = list(session.scalars(select(CoachAction).where(CoachAction.user_id == settings.user_id,
        CoachAction.idempotency_key.in_(action_keys))))
    jobs = list(session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id == settings.user_id,
        ProjectionOutbox.dedupe_key.in_([f'telegram:{settings.user_id}:{s}:reply' for s in source_ids]))))
    records = []
    consumed = 0
    for user in users[:limit]:
        source = user.source_event_id
        messages = [_row(r, ('conversation_id', 'source_event_id', 'role', 'content', 'ciphertext',
                             'privacy_class', 'event_id', 'created_at')) for r in rows if r.source_event_id == source]
        record = {'turn_id': token(settings, user.conversation_id), 'source_id': source,
                  'position': [ensure_aware(user.created_at).isoformat(), user.conversation_id],
                  'messages': messages,
                  'actions': [_row(a, ('action_id', 'action_type', 'status', 'proposal', 'idempotency_key'))
                              for a in actions if a.idempotency_key in (source, 'dialogue:' + hashlib.sha256(source.encode()).hexdigest(),
                                  'operation-result:'+source,'selection:'+source)],
                  'deliveries': [_row(j, ('job_id', 'status', 'event_id', 'completed_at')) for j in jobs
                                 if j.dedupe_key == f'telegram:{settings.user_id}:{source}:reply']}
        amount = len(json.dumps(record, default=_encode).encode())
        if consumed + amount > byte_limit:
            break
        consumed += amount
        records.append(record)
    context = [_row(r, ('conversation_id', 'source_event_id', 'role', 'content', 'ciphertext', 'privacy_class',
                        'event_id', 'created_at')) for r in rows if r.source_event_id not in sources]
    # Context has its own allowance inside the SAME overall byte limit.
    while context and consumed + len(json.dumps(context, default=_encode).encode()) > byte_limit:
        context.pop()
    event_ids = {m['event_id'] for r in records for m in r['messages'] if m['event_id']}
    events = list(session.scalars(select(Event).where(Event.user_id == settings.user_id,
        Event.event_id.in_(event_ids), Event.privacy_class.in_(ELIGIBLE))))
    body = {'version': 1, 'owner': settings.user_id, 'through': through.isoformat(), 'turns': records,
            'surrounding_context': context, 'events': [_row(e, ('event_id', 'event_type', 'source', 'source_event_id')) for e in events]}
    # Outcome/source references can be incomplete. Existence is not semantic proof.
    summaries = [{'turn_id': r['turn_id'], 'at': r['position'][0],
                  'message_count': len(r['messages']), 'assistant_present': any(m['role'] == 'assistant' for m in r['messages']),
                  'actions': [{'id': token(settings, a['action_id']), 'status': safe_label(a['status'])} for a in r['actions']],
                  'deliveries': [{'id': token(settings, j['job_id']), 'status': safe_label(j['status'])} for j in r['deliveries']]}
                 for r in records]
    position = records[-1]['position'] if records else (bound['position'] if bound else None)
    return {'version': 1, 'through': through.isoformat(), 'eligible_remaining_at_start': total,
            'collected': len(records), 'screened': 0, 'contextually_reviewed': 0, 'outcome_verified': 0,
            'remaining': total - len(records), 'oversize_first_turn': bool(users and not records),
            'next_cursor': _cursor(settings, position, through.isoformat()) if position else None,
            'turns': summaries, 'encrypted_packet': base64.b64encode(encrypt_history(
                json.dumps(body, default=_encode).encode(), settings, purpose='diagnostics')).decode(),
            'gaps': ['Quoted originals, complete tool traces and model usage may be unavailable; resolve before confirming a defect.',
                     'Encrypted material is not a deidentified export. Never print it as plaintext or send it to an external grader.']}


def _encode(value):
    if isinstance(value, bytes):
        return {'$bytes': base64.b64encode(value).decode()}
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError('Unsupported diagnostic value')


def collect_daily(session, settings, now=None):
    """Prepared worker collector. Off by default; no outreach or model requests."""
    if not settings.conversation_diagnostics_enabled:
        return None
    now = ensure_aware(now or utc_now())
    local = now.astimezone(ZoneInfo('Asia/Karachi'))
    if (local.hour, local.minute) < (8, 45):
        return None
    from .owner_lock import lock_owner
    lock_owner(session, settings.user_id)
    name = 'conversation_diagnostics'
    rows = list(session.scalars(select(JobRun).where(JobRun.job_name == name)
        .order_by(JobRun.started_at.desc()).limit(32)))
    owned = [r for r in rows if r.detail.get('owner') == settings.user_id]
    if any(r.detail.get('day') == local.date().isoformat() for r in owned):
        return None
    previous = owned[0].detail.get('cursor') if owned else None
    if previous:
        old = read_cursor(settings, previous)
        # A new frozen window retains the last position, not yesterday's cutoff.
        previous = _cursor(settings, old['position'], now.isoformat())
    page = collect_page(session, settings, cursor=previous, through=now)
    row = JobRun(job_name=name, status='completed', started_at=now, finished_at=now,
        detail={'owner': settings.user_id, 'day': local.date().isoformat(), 'cursor': page['next_cursor'],
                'collected': page['collected'], 'remaining': page['remaining'], 'reviewed': 0,
                'encrypted_packet': page['encrypted_packet'], 'version': 1})
    session.add(row)
    session.flush()
    return {'run_id': row.run_id, 'collected': page['collected'], 'remaining': page['remaining'], 'reviewed': 0}


def record_trace(session, settings, source_id, body):
    """Opt-in application result trace, never generated prose or hidden reasoning.

    Existing dialogue instrumentation excludes several deterministic paths. That
    coverage limitation remains explicit; this is not a universal tool tracer.
    """
    if not settings.conversation_diagnostics_enabled:
        return
    from .conversation_contract import BUILD
    identity = str(__import__('uuid').uuid5(__import__('uuid').NAMESPACE_URL,
        'diagnostic-trace:' + settings.user_id + ':' + source_id))
    event_id = body.get('event_id')
    event = session.get(Event, event_id) if event_id else None
    existing = session.get(JobRun, identity)
    if existing:
        return
    trace = {'owner': settings.user_id, 'source_ref': token(settings, source_id), 'build': BUILD,
             'route': 'dialogue_result', 'action_count': len(body.get('actions', [])),
             'delivery_count': len(body.get('delivery_job_ids', [])),
             'canonical_event_exists': bool(event and event.user_id == settings.user_id),
             'needs_clarification': bool(body.get('needs_clarification')),
             'model_rounds': body.get('usage_bounds', {}).get('model_rounds'),
             'tool_calls': body.get('usage_bounds', {}).get('tool_calls'),
             'tool_results': 'not_instrumented', 'per_turn_billing': 'not_linked'}
    operation=body.get('operation_outcome') or {}
    if operation:
        allowed={'commitment_complete','commitment_remove','commitment_restore','commitment_create',
            'commitment_reschedule','commitment_cancel','commitment_batch'}
        trace.update({'requested_operation':operation.get('requested_operation') if operation.get('requested_operation') in allowed else 'other',
            'resolved_operation':operation.get('resolved_operation') if operation.get('resolved_operation') in allowed else 'other',
            'executed_operations':[r['type'] for r in operation.get('results',[]) if r.get('type') in {
                'commitment_completed','commitment_removed','commitment_restored','commitment_create','commitment_reschedule','commitment_cancelled'}],
            'target_refs':[token(settings,r['commitment_id']) for r in operation.get('results',[]) if r.get('commitment_id')],
            'state_revision':operation.get('state_revision'),
            'changes':[{'target_ref':token(settings,r['commitment_id']),
                **{k:r[k] for k in ('status_before','status_after','revision','removed_before','removed_after') if k in r}}
                for r in operation.get('results',[]) if r.get('commitment_id')],
            'preview_ref':token(settings,operation['preview_id']) if operation.get('preview_id') else None})
    session.add(JobRun(run_id=identity, job_name='diagnostic_turn', status='completed',
                       finished_at=utc_now(), detail=trace))
