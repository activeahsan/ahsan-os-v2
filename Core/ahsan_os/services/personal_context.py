"""Evidence-linked self-report and descriptive anomaly candidates, not causation."""
import base64
from datetime import datetime,timedelta,timezone,date
from statistics import median
from zoneinfo import ZoneInfo
from sqlalchemy import select
from ..models import Event,ProjectionOutbox,Profile,utc_now
from ..privacy import deterministic_privacy
from ..schemas import EventCreate
from .conversation_history import encrypt_history,decrypt_history
from .event_store import create_event,canonical_hash,queue_projection
from .owner_lock import lock_owner

DETECTOR='robust-observation-v1'


def save_statement(session,settings,text,*,source_id,on,references,supersedes=None):
    from .permissions import require
    require(session,settings,'explicit_logging')
    if deterministic_privacy(text).value=='local_only':raise ValueError('Restricted context cannot be retained here')
    refs=[]
    for identity in references[:10]:
        row=session.get(Event,identity)
        if not row or row.user_id!=settings.user_id:raise ValueError('Context reference unavailable')
        refs.append(identity)
    encrypted=base64.b64encode(encrypt_history(text.encode(),settings)).decode()
    event,created=create_event(session,EventCreate(source='personal_context',source_event_id=source_id,
        event_type='context.statement',occurred_at_utc=utc_now(),source_timezone=settings.operational_timezone,
        operational_timezone=settings.operational_timezone,privacy_class='non_sensitive',
        payload={'context_date':on.isoformat(),'kind':'owner_explanation','qualifier':'self_reported',
            'references':refs,'text_ciphertext':encrypted,'safe_summary':'Owner-reported context retained; private text is encrypted.'},
        supersedes_event_id=supersedes,confidence=1),settings)
    if created:
        from .private_memory import private_memory_available,upsert_private_document
        if private_memory_available(settings):
            upsert_private_document(session,settings,document_id='context:'+event.event_id,source='personal_context',
                source_event_id=source_id,content=text,revision=1,document_type='owner_explanation',
                occurred_at=datetime.combine(on,datetime.min.time().replace(hour=12),ZoneInfo(settings.operational_timezone)))
        if settings.cloud_vault_materialization_enabled:
            queue_projection(session,event_id=event.event_id,target='obsidian',job_type='context_statement',
                payload={'event_id':event.event_id},dedupe_key='context-vault:'+event.event_id)
    return event


def statement_reply(session,settings,message,text,source_id):
    reply_id=(message.get('reply_to_message') or {}).get('message_id')
    if not reply_id:return None
    jobs=session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,
        ProjectionOutbox.target=='telegram',ProjectionOutbox.status=='completed').order_by(ProjectionOutbox.created_at.desc()).limit(1000))
    prompt=next((r for r in jobs if r.payload.get('anomaly_event_id') and reply_id in r.payload.get('message_ids',[])),None)
    if not prompt:return None
    if prompt.payload.get('context_answered') and prompt.payload.get('context_event_id'):
        from ..models import CoachAction
        from .permissions import require,policy_fingerprint
        require(session,settings,'corrections')
        previous=session.get(Event,prompt.payload['context_event_id'])
        if not previous or previous.user_id!=settings.user_id:return 'The original explanation is unavailable; nothing changed.'
        data={'operation':'context_correct','parameters':{'event_id':previous.event_id,
            'fingerprint':canonical_hash(previous.payload),'text':text,'prompt_id':prompt.job_id}}
        action=CoachAction(user_id=settings.user_id,action_type='telegram_change',status='proposed',idempotency_key=source_id,
            proposal={'ciphertext':base64.b64encode(encrypt_history(__import__('json').dumps(data).encode(),settings)).decode(),
                'fingerprint':canonical_hash(data),'policy_fingerprint':policy_fingerprint(session,settings),
                'expires_at':(utc_now()+timedelta(minutes=30)).isoformat()})
        session.add(action);session.flush()
        return 'Explanation correction preview for '+previous.payload['context_date']+':\n'+text+'\nReply confirm to replace the effective explanation; the original evidence will be retained.'
    if text.strip().lower() in {'skip','no idea','not sure','unknown'}:
        prompt.payload={**prompt.payload,'context_answered':True}
        return 'No explanation recorded. The reason remains unknown; I will not keep asking about this episode.'
    import re
    if '?' in text or re.search(r'\b(?:tomorrow|i will|going to)\b',text,re.I):return None
    event=save_statement(session,settings,text,source_id=source_id,on=date.fromisoformat(prompt.payload['context_date']),
        references=[prompt.payload['anomaly_event_id'],*prompt.payload.get('evidence_event_ids',[])])
    prompt.payload={**prompt.payload,'context_answered':True,'context_event_id':event.event_id}
    return 'Your explanation is saved for '+prompt.payload['context_date']+' as self-reported context, not a proven cause. '+('Obsidian saving is queued; device download is separate.' if settings.cloud_vault_materialization_enabled else 'It is retained in encrypted workspace context; no device save is claimed.')


def read_statements(session,settings,start,end,*,private_authorized=False):
    if not private_authorized:return {'error':'Private owner Telegram access is required'}
    from .permissions import require
    require(session,settings,'read_records')
    superseded=select(Event.supersedes_event_id).where(Event.user_id==settings.user_id,Event.supersedes_event_id.is_not(None))
    rows=session.scalars(select(Event).where(Event.user_id==settings.user_id,Event.event_type=='context.statement',Event.event_id.not_in(superseded),
        Event.payload['context_date'].as_string()>=start.isoformat(),Event.payload['context_date'].as_string()<=end.isoformat())
        .order_by(Event.created_at.desc()).limit(40))
    result=[]
    for row in rows:
        try:text=decrypt_history(base64.b64decode(row.payload['text_ciphertext']),settings).decode()
        except (ValueError,KeyError):continue
        result.append({'event_id':row.event_id,'date':row.payload['context_date'],'text':text[:2000],
            'qualifier':'self_reported_explanation_not_proven_cause','references':row.payload['references'],
            **({'journal_id':row.payload['journal_id']} if row.payload.get('journal_id') else {})})
    return {'statements':result,'scope':'owner_private_telegram'}


def correct_statement(session,settings,parameters,source_id):
    from .permissions import require
    require(session,settings,'corrections');lock_owner(session,settings.user_id)
    if set(parameters)!={'event_id','fingerprint','text','prompt_id'}:raise ValueError('Invalid correction')
    old=session.get(Event,parameters['event_id']);prompt=session.get(ProjectionOutbox,parameters['prompt_id'])
    if (not old or old.user_id!=settings.user_id or old.event_type!='context.statement'
            or canonical_hash(old.payload)!=parameters['fingerprint'] or not prompt or prompt.user_id!=settings.user_id
            or prompt.payload.get('context_event_id')!=old.event_id):raise ValueError('Explanation changed; preview again')
    new=save_statement(session,settings,parameters['text'],source_id=source_id,on=date.fromisoformat(old.payload['context_date']),
        references=old.payload['references'],supersedes=old.event_id)
    from ..models import PrivateMemoryDocument
    indexed=session.scalar(select(PrivateMemoryDocument).where(PrivateMemoryDocument.user_id==settings.user_id,
        PrivateMemoryDocument.document_id=='context:'+old.event_id))
    if indexed and indexed.user_id==settings.user_id:indexed.deleted_at=utc_now()
    prompt.payload={**prompt.payload,'context_event_id':new.event_id}
    return {'type':'context_corrected','event_id':new.event_id,'message':'Explanation corrected. Original evidence is retained; published reports are unchanged. Obsidian projection is queued separately if enabled.'}


def evaluate(session,settings,now):
    """Always shadow first. Gates and independent outreach flag are fail closed."""
    from .permissions import policy
    from .metric_resolution import resolve_metrics
    from .routine import routine_preferences,is_quiet
    p=lock_owner(session,settings.user_id);permissions=policy(session,settings)
    if not permissions.read_records:return 0
    local=now.astimezone(ZoneInfo(settings.operational_timezone));today=local.date()
    data=p.profile_data or {}
    if not data.get('anomaly_shadow_started_at'):
        p.profile_data={**data,'anomaly_shadow_started_at':now.isoformat()};data=p.profile_data
    records=resolve_metrics(session,settings.user_id,today-timedelta(days=29),today)
    groups={}
    for r in records:
        if r['name'] not in {'steps','sleep_duration','time_in_bed','focused_minutes','practice_minutes'} or not r['is_current'] or not isinstance(r['value'],(int,float)):continue
        origin=session.get(Event,r.get('original_event_id') or r['event_id'])
        if not origin:continue
        if r['name'] in {'focused_minutes','practice_minutes'} and (origin.payload.get('status')!='completed' or origin.payload.get('pillar')=='work'):continue
        key=(r['name'],r['measurement_source'],r['unit'],r.get('source_partition'),origin.time_policy_version)
        groups.setdefault(key,[]).append(r)
    for key,rows in sorted(groups.items(),key=lambda item:str(item[0])):
        name=key[0];daily={}
        for r in sorted(rows,key=lambda r:r['observed_at']):daily[r['date']]=r
        eligible=[r for d,r in daily.items() if d<today.isoformat() or name in {'sleep_duration','time_in_bed'}]
        if not eligible:continue
        candidate=max(eligible,key=lambda r:r['observed_at']);at=datetime.fromisoformat(candidate['observed_at'])
        origin=session.get(Event,candidate.get('original_event_id') or candidate['event_id'])
        if now-at>timedelta(hours=36) or now-at<timedelta(0):continue
        if name in {'sleep_duration','time_in_bed'} and now-origin.created_at.replace(tzinfo=origin.created_at.tzinfo or timezone.utc)>timedelta(hours=6):continue
        baseline=[r['value'] for r in eligible if r['date']<candidate['date'] and r['date']>=(date.fromisoformat(candidate['date'])-timedelta(days=28)).isoformat()]
        minimum=10 if name in {'focused_minutes','practice_minutes'} else 14
        if len(baseline)<minimum:continue
        center=median(baseline);mad=median(abs(v-center) for v in baseline)
        absolute=3000 if name=='steps' else 2 if name in {'sleep_duration','time_in_bed'} else 60
        if abs(candidate['value']-center)<=max(absolute,3*1.4826*mad):continue
        recent=list(session.scalars(select(Event).where(Event.user_id==settings.user_id,Event.event_type=='observation.anomaly_candidate',
            Event.created_at>=now-timedelta(days=7))))
        if any(e.payload.get('metric')==name for e in recent):continue
        identity=canonical_hash({'detector':DETECTOR,'metric':candidate['metric_id'],'revision':candidate['revision']})
        event,created=create_event(session,EventCreate(source='anomaly_detector',source_event_id=identity,
            event_type='observation.anomaly_candidate',occurred_at_utc=now,source_timezone=settings.operational_timezone,
            operational_timezone=settings.operational_timezone,privacy_class='non_sensitive',payload={
                'metric':name,'value':candidate['value'],'baseline_median':center,'baseline_days':len(baseline),
                'date':candidate['date'],'evidence_event_ids':[candidate['event_id']],
                'safe_summary':'Descriptive deviation; explanation unknown; not a diagnosis.','detector':DETECTOR},confidence=1),settings)
        if not created:continue
        elapsed=now-datetime.fromisoformat(data['anomaly_shadow_started_at'])
        pref=routine_preferences(session,settings)
        from .conversation_history import owned_conversations
        active=any(r.role=='user' and r.created_at.replace(tzinfo=r.created_at.tzinfo or timezone.utc)>now-timedelta(minutes=10)
            for r in owned_conversations(session,settings.user_id,20))
        if (not getattr(settings,'proactive_anomalies_enabled',False) or not permissions.anomaly_questions or elapsed<timedelta(days=7)
                or active or is_quiet(local,pref) or data.get('rest_day_operational_date')==today.isoformat()
                or (p.checkins_paused_until and p.checkins_paused_until.replace(tzinfo=p.checkins_paused_until.tzinfo or timezone.utc)>now)
                or (data.get('sleep_until') and datetime.fromisoformat(data['sleep_until'])>now)):continue
        jobs=list(session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,
            ProjectionOutbox.target=='telegram',ProjectionOutbox.created_at>=now-timedelta(days=7))))
        if any(j.payload.get('anomaly_event_id') and not j.payload.get('context_answered') and j.status not in {'cancelled','blocked'} for j in jobs):continue
        today_jobs=[j for j in jobs if j.created_at.replace(tzinfo=j.created_at.tzinfo or timezone.utc).astimezone(ZoneInfo(settings.operational_timezone)).date()==today]
        if any(j.payload.get('anomaly_event_id') for j in today_jobs):continue
        if sum(bool(j.payload.get('routine_notification')) and not j.payload.get('prayer') and not j.payload.get('commitment_id') for j in today_jobs)>=3:continue
        from .checkins import _enqueue
        label='Time in Bed' if name=='time_in_bed' else name.replace('_',' ')
        return _enqueue(session,settings,'anomaly-question:'+event.event_id,
            f'Your recorded {label} on {candidate["date"]} was {candidate["value"]:g} {candidate["unit"]}, versus a recent median of {center:g}. Was there something that helps explain it? You can skip; I will not infer a cause.',
            anomaly_event_id=event.event_id,context_date=candidate['date'],evidence_event_ids=[candidate['event_id']],expires_at=(now+timedelta(hours=2)).isoformat())
    return 0
