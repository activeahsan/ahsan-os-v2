"""Operator-only exact release of never-attempted OS-009 projection identities."""
from datetime import datetime,timedelta
from sqlalchemy import select
from ..models import Event,CoachAction,ProjectionOutbox,utc_now
from ..operational_time import ensure_aware
from .chatgpt_gateway import pack,unpack
from .event_store import canonical_hash
from .worker_recovery import DATE_REPAIR_TARGETS,job_fingerprint,runtime_fingerprint
from .owner_lock import lock_owner
from .permissions import require,policy_fingerprint

def event_hash(event):return canonical_hash({c.name:getattr(event,c.name) for c in Event.__table__.columns})

def inventory(session,settings,repair):
    require(session,settings,'corrections')
    original=session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,CoachAction.action_type=='date_reattribution',CoachAction.idempotency_key=='os009-reattribution:'+repair,CoachAction.status=='completed'))
    if not original:raise ValueError('Completed approved date repair required')
    events=list(session.scalars(select(Event).where(Event.user_id==settings.user_id,Event.event_id.in_(DATE_REPAIR_TARGETS))))
    if len(events)!=4 or any(str(e.operational_date)!=DATE_REPAIR_TARGETS[e.event_id] or e.payload.get('date_reattribution',{}).get('repair')!=repair for e in events):raise ValueError('Corrected records changed')
    lookup={e.event_id:e for e in events}
    jobs=list(session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.event_id.in_(lookup)).order_by(ProjectionOutbox.job_id)))
    if len(jobs)!=12 or {(j.event_id,j.target) for j in jobs}!={(e,t) for e in lookup for t in ('dashboard','sheets','obsidian')}:raise ValueError('Projection inventory differs from exact 12-job scope')
    if any(j.status!='pending' or j.attempts or j.locked_at or j.last_error or j.completed_at or j.payload.get('date_projection_release') for j in jobs):raise ValueError('Only never-attempted known projections may be released')
    return [{'id':j.job_id,'event_id':j.event_id,'target':j.target,'job_type':j.job_type,'fingerprint':job_fingerprint(j,session),'event_hash':event_hash(lookup[j.event_id]),'payload_hash':canonical_hash(j.payload)} for j in jobs]

def prepare(session,settings,repair):
    lock_owner(session,settings.user_id)
    from .conversation_contract import BUILD
    plan={'owner':settings.user_id,'repair':repair,'jobs':inventory(session,settings,repair),'policy':policy_fingerprint(session,settings),'runtime':runtime_fingerprint(settings),'build':BUILD,'expires_at':(utc_now()+timedelta(minutes=30)).isoformat()}
    return {'fingerprint':canonical_hash(plan),'ciphertext':pack(plan,settings),'expires_at':plan['expires_at'],'counts':{'dashboard':4,'sheets':4,'obsidian':4},'effects':'Existing corrected event projections only; no new event, award, commitment, Calendar write or old intake replay.'}

def approve(session,settings,packet,fingerprint,*,production_approved=False):
    if not production_approved:raise ValueError('Separate exact projection approval required')
    lock_owner(session,settings.user_id);require(session,settings,'corrections')
    plan=unpack(packet['ciphertext'],settings)
    if packet['fingerprint']!=fingerprint or canonical_hash(plan)!=fingerprint or plan['owner']!=settings.user_id:raise ValueError('Projection approval mismatch')
    key='date-projection-release:'+fingerprint
    old=session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,CoachAction.idempotency_key==key))
    if old:return {'action_id':old.action_id,'job_ids':[i['id'] for i in plan['jobs']],'state':'already_approved'}
    from .conversation_contract import BUILD
    if ensure_aware(utc_now())>ensure_aware(datetime.fromisoformat(plan['expires_at'])) or plan['policy']!=policy_fingerprint(session,settings) or plan['runtime']!=runtime_fingerprint(settings) or plan['build']!=BUILD:raise ValueError('Projection preview expired or policy/runtime changed')
    if inventory(session,settings,plan['repair'])!=plan['jobs']:raise ValueError('Projection inventory changed')
    action=CoachAction(user_id=settings.user_id,action_type='date_projection_release',status='confirmed',confirmed_at=utc_now(),idempotency_key=key,proposal={'fingerprint':fingerprint,'ciphertext':packet['ciphertext']})
    session.add(action);session.flush()
    for item in plan['jobs']:
        job=session.get(ProjectionOutbox,item['id']);job.payload={**job.payload,'date_projection_release':action.action_id}
    return {'action_id':action.action_id,'job_ids':[i['id'] for i in plan['jobs']],'state':'approved_queued','new_events':0,'new_awards':0}

def validate_claim(session,settings,job):
    action=session.get(CoachAction,job.payload.get('date_projection_release'))
    if not action or action.user_id!=settings.user_id or action.action_type!='date_projection_release' or action.status not in ('confirmed','completed'):return False
    plan=unpack(action.proposal['ciphertext'],settings)
    if canonical_hash(plan)!=action.proposal['fingerprint'] or plan['policy']!=policy_fingerprint(session,settings) or plan['runtime']!=runtime_fingerprint(settings):return False
    item=next((i for i in plan['jobs'] if i['id']==job.job_id),None)
    event=session.get(Event,job.event_id)
    payload={k:v for k,v in job.payload.items() if k not in ('date_projection_release','provider_http_status')}
    return bool(item and event and event.user_id==settings.user_id and item['event_id']==job.event_id and item['target']==job.target and item['job_type']==job.job_type and item['event_hash']==event_hash(event) and item['payload_hash']==canonical_hash(payload))
