"""Atomic owner-confirmed completion, shared by every interactive channel."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from sqlalchemy import select
from ..models import Commitment, Event, utc_now
from ..operational_time import ensure_aware
from ..schemas import EventCreate
from .event_store import create_event, canonical_hash, queue_projection
from .owner_lock import lock_owner
from .scoring import xp_receipt


class CompletionDateRequired(ValueError):
    pass


def complete_commitment(session, settings, identity, revision, *, timezone_name,
                        completed_on=None, evidence_event_id=None, now=None,
                        actual_start=None, actual_end=None):
    from .permissions import require
    require(session,settings,'explicit_logging')
    # Owner first, then record: the same lock order as scoring and dashboard actions.
    lock_owner(session, settings.user_id)
    row = session.scalar(select(Commitment).join(Event, Event.event_id == Commitment.event_id)
        .where(Event.user_id == settings.user_id, Commitment.commitment_id == identity).with_for_update())
    if not row or row.archived_at:
        raise ValueError('Commitment is unavailable')
    if row.status == 'cancelled':
        raise ValueError('Cancelled commitments are preserved and cannot be completed')
    if row.status == 'completed':
        evidence = session.get(Event, row.evidence_event_id)
        return {'type':'commitment_completed', 'commitment_id':identity, 'event_id':row.evidence_event_id,
            'created':False, 'message':'Already completed. No duplicate event or XP. '+(xp_receipt(session,evidence) if evidence else '')}
    if row.revision != revision:
        from .actions import ActionConflict
        raise ActionConflict('Commitment changed; reload before confirming')
    status_before=row.status
    now = now or utc_now()
    today = now.astimezone(ZoneInfo(timezone_name)).date()
    if bool(actual_start)!=bool(actual_end):
        raise ValueError('Both actual start and end are required')
    actual_interval=None
    if actual_start:
        actual_start=datetime.fromisoformat(actual_start) if isinstance(actual_start,str) else actual_start
        actual_end=datetime.fromisoformat(actual_end) if isinstance(actual_end,str) else actual_end
        if not actual_start.tzinfo or not actual_end.tzinfo or actual_end<=actual_start or actual_end>now:
            raise ValueError('Actual interval must be timezone-aware, ordered and in the past')
        end_day=actual_end.astimezone(ZoneInfo(timezone_name)).date()
        if completed_on and str(completed_on)!=end_day.isoformat():
            raise ValueError('Completion date differs from the actual interval')
        completed_on=end_day.isoformat()
        actual_interval={'start':actual_start.astimezone(timezone.utc).isoformat(),
            'end':actual_end.astimezone(timezone.utc).isoformat(),'timezone':timezone_name}
    if evidence_event_id:
        from .lifecycle import archived_ids
        evidence = session.scalar(select(Event).where(Event.user_id == settings.user_id,
            Event.event_id == evidence_event_id, Event.privacy_class != 'local_only'))
        if (not evidence or not evidence.event_type.startswith('completion.') or
                evidence.payload.get('status') != 'completed' or evidence.event_id in archived_ids(session,settings.user_id)):
            raise ValueError('Choose a current owned completion activity')
        used = session.scalar(select(Commitment).where(Commitment.evidence_event_id == evidence_event_id,
            Commitment.commitment_id != identity))
        if used:
            raise ValueError('That activity is already linked to another commitment')
        created = False
    else:
        if not completed_on and now - ensure_aware(row.scheduled_start_utc or row.created_at) > timedelta(days=1):
            raise CompletionDateRequired('When was this completed? Choose Today, Yesterday or the actual date.')
        if actual_interval:
            occurred=actual_end.astimezone(timezone.utc)
        elif completed_on:
            actual = date.fromisoformat(completed_on) if isinstance(completed_on,str) else completed_on
            if actual > today:
                raise ValueError('Completion date cannot be in the future')
            occurred = min(datetime.combine(actual,datetime.min.time().replace(hour=12),ZoneInfo(timezone_name)).astimezone(timezone.utc),now)
        else:
            occurred = now
        evidence, created = create_event(session,EventCreate(source='dashboard_command',
            source_event_id=f'{settings.user_id}:commitment:{identity}:completion', event_type='completion.verified',
            occurred_at_utc=occurred, source_timezone=timezone_name, operational_timezone=timezone_name,
            privacy_class='non_sensitive', payload={'safe_summary':'Commitment completed by owner',
                'pillar':row.pillar, 'status':'completed', 'commitment_id':identity,
                'evidence':canonical_hash({'owner':settings.user_id,'commitment_id':identity,'date':occurred.isoformat()}),
                'evidence_kind':'self_reported', 'time_precision':'interval' if actual_interval else 'day' if completed_on else 'instant',
                **({'actual_interval':actual_interval} if actual_interval else {})},confidence=1),settings)
        if created:
            for target in ('dashboard','sheets','obsidian'):
                queue_projection(session,event_id=evidence.event_id,target=target,job_type='event_projection',
                    payload={'event_id':evidence.event_id},dedupe_key=f'event:{evidence.event_id}:{target}')
    row.status='completed'; row.evidence_event_id=evidence.event_id; row.revision+=1; row.updated_at=now
    session.flush()
    return {'type':'commitment_completed','commitment_id':identity,'event_id':evidence.event_id,
        'status_before':status_before,'status_after':row.status,'revision':row.revision,
        'created':created,'completed_on':ensure_aware(evidence.occurred_at_utc).astimezone(ZoneInfo(timezone_name)).date().isoformat(),
        'message':('Marked done with self-reported evidence. ' if not evidence_event_id else 'Completed using linked activity. ')+xp_receipt(session,evidence)}
