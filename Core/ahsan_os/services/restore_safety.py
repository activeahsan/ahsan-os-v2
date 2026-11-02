"""Administrative lifecycle overlay for an isolated recovery destination.

Not an assistant tool or an automatic restore endpoint. Keep workers stopped
until a trusted post-backup manifest has been reviewed and reconciled.
"""
from datetime import datetime
from sqlalchemy import select
from ..models import Event,Commitment,ProjectionOutbox
from ..operational_time import ensure_aware
from .event_store import canonical_hash
from .owner_lock import lock_owner


def lifecycle_manifest(session,settings):
    rows=session.scalars(select(Event).where(Event.user_id==settings.user_id,
        Event.event_type.in_(['commitment.archived','commitment.restored'])).order_by(Event.created_at,Event.event_id))
    entries=[{'id':r.payload['target_commitment_id'],'revision':r.payload['revision'],
        'archived':r.event_type=='commitment.archived','at':ensure_aware(r.occurred_at_utc).isoformat(),'source_event_id':r.event_id} for r in rows]
    body={'owner':settings.user_id,'entries':entries}
    return {**body,'fingerprint':canonical_hash(body)}


def preview_overlay(session,settings,manifest):
    if set(manifest)!={'owner','entries','fingerprint'} or manifest['owner']!=settings.user_id or not isinstance(manifest['entries'],list) or len(manifest['entries'])>10000:
        raise ValueError('Recovery lifecycle manifest invalid')
    if canonical_hash({k:v for k,v in manifest.items() if k!='fingerprint'})!=manifest['fingerprint']:raise ValueError('Recovery manifest fingerprint changed')
    latest={}
    for item in manifest['entries']:
        if set(item)!={'id','revision','archived','at','source_event_id'} or type(item['revision']) is not int or item['revision']<1 or type(item['archived']) is not bool:
            raise ValueError('Invalid lifecycle receipt')
        ensure_aware(datetime.fromisoformat(item['at']))
        previous=latest.get(item['id'])
        if previous and previous['revision']>=item['revision']:raise ValueError('Lifecycle receipts must be strictly revision ordered')
        latest[item['id']]=item
    changes=[]
    for identity,item in sorted(latest.items()):
        row=session.scalar(select(Commitment).join(Event,Event.event_id==Commitment.event_id).where(
            Event.user_id==settings.user_id,Commitment.commitment_id==identity))
        if row is None:raise ValueError('Recovery is incomplete: lifecycle target missing')
        if row.revision>item['revision']:continue
        if row.revision==item['revision']:
            if bool(row.archived_at)!=item['archived']:raise ValueError('Recovery lifecycle conflict')
            continue
        changes.append({'id':identity,'expected_revision':row.revision,'revision':item['revision'],
            'archived_at':item['at'] if item['archived'] else None,'status_preserved':row.status})
    body={'owner':settings.user_id,'manifest_fingerprint':manifest['fingerprint'],'changes':changes}
    return {**body,'fingerprint':canonical_hash(body)}


def apply_overlay(session,settings,manifest,preview,*,confirmed=False):
    if not confirmed:raise ValueError('Explicit isolated-recovery approval required')
    lock_owner(session,settings.user_id)
    if preview_overlay(session,settings,manifest)!=preview:raise ValueError('Recovery preview changed')
    for change in preview['changes']:
        row=session.get(Commitment,change['id']);row.revision=change['revision']
        row.archived_at=datetime.fromisoformat(change['archived_at']) if change['archived_at'] else None
        if row.archived_at:
            for job in session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,
                ProjectionOutbox.target=='telegram',ProjectionOutbox.status.in_(['pending','blocked']))):
                if job.payload.get('commitment_id')==row.commitment_id or row.commitment_id in job.payload.get('review_commitment_ids',[]):
                    job.status='cancelled';job.last_error='recovery_lifecycle_overlay'
    return {'reconciled':len(preview['changes']),'manifest_fingerprint':manifest['fingerprint'],'workers_must_remain_stopped_until_reviewed':True}
