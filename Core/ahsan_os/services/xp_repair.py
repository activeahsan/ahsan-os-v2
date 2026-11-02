"""Preview and explicitly confirmed historical awards; original evidence is immutable."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from sqlalchemy import select, func
from ..models import CoachAction, Event, Metric, Profile, XPLedger, utc_now
from ..operational_time import ensure_aware
from .event_store import canonical_hash
from .scoring import SCORING_VERSION, CATEGORY_CAPS
from .lifecycle import archived_ids


def preview_repair(session,settings):
    hidden=archived_ids(session,settings.user_id)
    replaced=set(session.scalars(select(Event.supersedes_event_id).where(
        Event.user_id==settings.user_id,Event.supersedes_event_id.is_not(None))))
    awarded=set(session.scalars(select(XPLedger.event_id).join(Event,Event.event_id==XPLedger.event_id)
        .where(Event.user_id==settings.user_id,XPLedger.category=='completion')))
    events=session.scalars(select(Event).where(Event.user_id==settings.user_id,
        Event.event_type.startswith('completion.'),Event.privacy_class!='local_only')
        .order_by(Event.operational_date,Event.event_id).limit(500))
    candidates=[]
    for event in events:
        if event.event_id in awarded or event.event_id in hidden or event.event_id in replaced or event.supersedes_event_id:
            continue
        candidates.append({'event_id':event.event_id,'date':event.operational_date.isoformat(),
            'source':event.source,'event_type':event.event_type,'requested_points':10,
            'requires_completion_confirmation':True,'evidence_hash':canonical_hash(event.payload)})
    data={'candidates':candidates,'expires_at':(utc_now()+timedelta(hours=24)).isoformat(),
          'scoring_version':SCORING_VERSION}
    digest=canonical_hash(data)
    action=CoachAction(user_id=settings.user_id,action_type='xp_repair',proposal={**data,'input_hash':digest},
        status='proposed',idempotency_key='xp-repair:'+digest)
    session.add(action);session.flush()
    return {'preview_id':action.action_id,**action.proposal,'historical_reports_unchanged':True}


def confirm_repair(session,settings,preview_id,event_ids,input_hash):
    from .owner_lock import lock_owner
    lock_owner(session, settings.user_id)
    action=session.scalar(select(CoachAction).where(CoachAction.action_id==preview_id,
        CoachAction.user_id==settings.user_id,CoachAction.action_type=='xp_repair').with_for_update())
    if not action or action.proposal.get('input_hash')!=input_hash:
        raise ValueError('Repair preview is unavailable')
    selection_hash=canonical_hash(sorted(event_ids))
    if action.status=='completed':
        if action.proposal.get('selection_hash') != selection_hash:
            raise ValueError('This preview was already confirmed with a different selection')
        return action.proposal['result']
    if action.status!='proposed':raise ValueError('Repair preview is no longer pending')
    if datetime.fromisoformat(action.proposal['expires_at'])<utc_now():
        raise ValueError('Repair preview expired')
    if not event_ids or len(event_ids)>50 or len(set(event_ids))!=len(event_ids):
        raise ValueError('Select between one and 50 distinct records')
    candidates={c['event_id']:c for c in action.proposal['candidates']}
    if not set(event_ids)<=set(candidates):raise ValueError('Record was not in this preview')
    hidden=archived_ids(session,settings.user_id)
    replaced=set(session.scalars(select(Event.supersedes_event_id).where(
        Event.user_id==settings.user_id,Event.supersedes_event_id.is_not(None))))
    selected=[]
    for identity in event_ids:
        event=session.scalar(select(Event).where(Event.event_id==identity,Event.user_id==settings.user_id).with_for_update())
        if (not event or event.privacy_class=='local_only' or identity in hidden or identity in replaced
            or event.supersedes_event_id or canonical_hash(event.payload)!=candidates[identity]['evidence_hash']):
            raise ValueError('Original evidence changed; preview again')
        selected.append(event)
    awarded=[]
    for event in selected:
        identity=event.event_id
        existing=session.scalar(select(XPLedger).where(XPLedger.event_id==identity,XPLedger.category=='completion'))
        if existing:continue
        used=session.scalar(select(func.coalesce(func.sum(XPLedger.points),0)).join(Event,Event.event_id==XPLedger.event_id)
            .where(Event.user_id==settings.user_id,XPLedger.operational_date==event.operational_date,
                   XPLedger.scoring_version==SCORING_VERSION,XPLedger.category=='completion'))
        points=min(Decimal('10'),max(Decimal('0'),CATEGORY_CAPS['completion']-Decimal(str(used))))
        if points:
            row=XPLedger(event_id=identity,scoring_version=SCORING_VERSION,category='completion',points=points,
                reason='approved historical completion repair',operational_date=event.operational_date,
                evidence={'preview_id':preview_id,'confirmation_kind':'owner_confirmed_completion','input_hash':input_hash})
            session.add(row);session.flush();awarded.append({'event_id':identity,'points':float(points)})
    result={'awards':awarded,'total_points':sum(x['points'] for x in awarded),'historical_reports_unchanged':True}
    action.status='completed';action.confirmed_at=utc_now();action.proposal={**action.proposal,'selection_hash':selection_hash,'result':result}
    return result
