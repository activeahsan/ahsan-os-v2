"""Administrative preview/apply only; never an unrestricted assistant tool."""
from sqlalchemy import select
from ..models import Commitment, Event, CalendarLink, ProjectionOutbox, utc_now
from ..operational_time import ensure_aware
from ..schemas import EventCreate
from .event_store import canonical_hash, create_event
from .owner_lock import lock_owner


def preview_archive(session, settings, identities, cutoff):
    if not identities or len(identities)>100 or len(set(identities))!=len(identities):
        raise ValueError('Select exact unique commitment IDs')
    rows=list(session.scalars(select(Commitment).join(Event,Event.event_id==Commitment.event_id).where(
        Event.user_id==settings.user_id, Commitment.commitment_id.in_(identities))))
    if len(rows)!=len(identities):raise ValueError('Commitment unavailable')
    records=[]
    for row in sorted(rows,key=lambda r:r.commitment_id):
        link=session.scalar(select(CalendarLink).where(CalendarLink.commitment_id==row.commitment_id))
        if row.archived_at or row.status!='proposed' or ensure_aware(row.created_at)>ensure_aware(cutoff) or link:
            raise ValueError('Cleanup inventory changed or contains an ineligible item')
        records.append({'id':row.commitment_id,'revision':row.revision,'status':row.status,
            'event_id':row.event_id,'evidence_event_id':row.evidence_event_id,
            'start':ensure_aware(row.scheduled_start_utc).isoformat() if row.scheduled_start_utc else None,
            'end':ensure_aware(row.scheduled_end_utc).isoformat() if row.scheduled_end_utc else None})
    result={'owner':settings.user_id,'cutoff':ensure_aware(cutoff).isoformat(),'items':records}
    return {**result,'fingerprint':canonical_hash(result)}


def apply_archive(session, settings, manifest, *, confirmed=False):
    if not confirmed or manifest.get('owner')!=settings.user_id:
        raise ValueError('Separate owner approval of the exact cleanup is required')
    from datetime import datetime
    lock_owner(session,settings.user_id)
    current=preview_archive(session,settings,[item['id'] for item in manifest['items']],datetime.fromisoformat(manifest['cutoff']))
    if current!=manifest:raise ValueError('Cleanup inventory changed; preview again')
    now=utc_now()
    with session.begin_nested():
        for item in current['items']:
            row=session.get(Commitment,item['id'])
            row.archived_at=now;row.revision+=1;row.updated_at=now
            create_event(session,EventCreate(source='commitment_archive',
                source_event_id=f'{settings.user_id}:{manifest["fingerprint"]}:{row.commitment_id}',
                event_type='commitment.archived',occurred_at_utc=now,source_timezone=settings.operational_timezone,
                operational_timezone=settings.operational_timezone,privacy_class='non_sensitive',
                payload={'target_commitment_id':row.commitment_id,'revision':row.revision},confidence=1),settings)
            jobs=session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,
                ProjectionOutbox.status.in_(['pending','blocked']),ProjectionOutbox.target=='telegram'))
            for job in jobs:
                if job.payload.get('commitment_id')==row.commitment_id or row.commitment_id in job.payload.get('review_commitment_ids',[]):
                    job.status='cancelled';job.last_error='commitment_archived'
    return {'archived':len(current['items']),'fingerprint':manifest['fingerprint']}


def restore_commitment(session, settings, identity, expected_revision, *, confirmed=False):
    if not confirmed:raise ValueError('Explicit restore confirmation is required')
    lock_owner(session,settings.user_id)
    row=session.scalar(select(Commitment).join(Event,Event.event_id==Commitment.event_id).where(
        Event.user_id==settings.user_id,Commitment.commitment_id==identity).with_for_update())
    if not row or not row.archived_at or row.revision!=expected_revision:
        raise ValueError('Archive revision changed or unavailable')
    row.archived_at=None;row.revision+=1;row.updated_at=utc_now()
    create_event(session,EventCreate(source='commitment_archive',source_event_id=f'{settings.user_id}:{identity}:restore:{row.revision}',
        event_type='commitment.restored',occurred_at_utc=row.updated_at,source_timezone=settings.operational_timezone,
        operational_timezone=settings.operational_timezone,privacy_class='non_sensitive',
        payload={'target_commitment_id':identity,'revision':row.revision},confidence=1),settings)
    return {'id':identity,'revision':row.revision,'status':row.status}
