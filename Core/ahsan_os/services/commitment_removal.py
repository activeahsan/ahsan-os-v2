"""Individual owner-confirmed, recoverable removal; never delete parent evidence."""
from sqlalchemy import select
from ..models import Commitment, Event, CalendarLink, ProjectionOutbox, utc_now
from ..schemas import EventCreate
from .event_store import create_event, queue_projection
from .owner_lock import lock_owner


def removed_records(session,settings):
    rows=session.scalars(select(Commitment).join(Event,Event.event_id==Commitment.event_id).where(
        Event.user_id==settings.user_id,Commitment.archived_at.is_not(None)).order_by(Commitment.archived_at.desc()).limit(100))
    return [{'id':r.commitment_id,'title':r.title,'revision':r.revision,
        'status':r.status,'removed_at':r.archived_at.isoformat()} for r in rows]


def remove(session,settings,identity,revision):
    from .actions import ActionConflict
    lock_owner(session,settings.user_id)
    row=session.scalar(select(Commitment).join(Event,Event.event_id==Commitment.event_id).where(
        Event.user_id==settings.user_id,Commitment.commitment_id==identity).with_for_update())
    if not row:raise ValueError('Commitment unavailable')
    key=f'{settings.user_id}:{identity}:remove:{revision}'
    prior=session.scalar(select(Event).where(Event.user_id==settings.user_id,
        Event.source=='commitment_remove',Event.source_event_id==key))
    if prior:return prior.payload['receipt']
    if row.archived_at or row.revision!=revision:raise ActionConflict('Commitment changed; preview again')
    now=utc_now()
    row.archived_at=now;row.updated_at=now;row.revision+=1
    # Marking the overlay does not complete/cancel its business history or touch XP.
    jobs=session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,
        ProjectionOutbox.status.in_(['pending','blocked']),ProjectionOutbox.target.in_(['telegram','calendar'])))
    for job in jobs:
        if job.payload.get('commitment_id')==identity or identity in job.payload.get('review_commitment_ids',[]):
            job.status='cancelled';job.last_error='commitment_removed'
    link=session.scalar(select(CalendarLink).where(CalendarLink.commitment_id==identity))
    calendar_job=None
    if link:
        calendar_job=queue_projection(session,event_id=row.event_id,user_id=settings.user_id,
            target='calendar',job_type='calendar_cancel',payload={'commitment_id':identity,'removal_revision':row.revision},
            dedupe_key=f'commitment:{identity}:removed:{row.revision}:calendar')
    receipt={'type':'commitment_removed','commitment_id':identity,'revision':row.revision,
        'status_before':row.status,'status_after':row.status,'removed_before':False,'removed_after':True,
        'delivery_job_id':calendar_job.job_id if calendar_job else None,
        'message':'Removed “'+row.title+'” from active lists and reminders. Not completed; no XP awarded. '
            +'History is recoverable in Calendar → Removed commitments.'
            +(' Linked Calendar cancellation is queued, not yet confirmed.' if calendar_job else ' No linked Calendar event was found.')}
    create_event(session,EventCreate(source='commitment_remove',source_event_id=key,event_type='commitment.removed',
        occurred_at_utc=now,source_timezone=settings.operational_timezone,operational_timezone=settings.operational_timezone,
        privacy_class='non_sensitive',payload={'target_commitment_id':identity,'revision':row.revision,'receipt':receipt},confidence=1),settings)
    session.flush()
    return receipt
