"""Confirmed, typed dashboard actions; canonical writes are idempotent at the command boundary."""
import hashlib
import json
import math
from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from ..crypto import read_key, seal
from ..models import Commitment, EncryptedEnvelope, Event, Metric, ProjectionOutbox
from ..operational_time import ensure_aware
from ..privacy import deterministic_privacy
from ..schemas import EventCreate, PrivacyClass
from .dashboard import clock_metadata
from .event_store import create_event, queue_projection, canonical_hash
from .retention import calculate_envelope_expiry

class ActionConflict(ValueError): pass
class Params(BaseModel):
    model_config=ConfigDict(extra='forbid')
class LogParams(Params):
    pillar: Literal['business','work','health','learning','ca_studies','personal']
    status: Literal['planned','started','completed']
    summary: str = Field(min_length=1,max_length=1000)
    evidence: str | None = Field(default=None,max_length=500)
    metric: str | None = None
    value: float | None = None
    occurred_at: datetime | None = None
    occurred_on: date | None = None
    source_timezone: str | None = None
    award_category: Literal['completion','outcome','capacity','review'] = 'completion'
class CommitmentParams(Params):
    title: str = Field(min_length=1,max_length=200)
    pillar: Literal['business','work','health','learning','ca_studies','personal']
    start: datetime | None = None
    end: datetime | None = None
    commitment_id: str | None = Field(default=None,max_length=36)
    revision: int | None = Field(default=None,ge=1)
    evidence_event_id: str | None = Field(default=None,max_length=36)

def activity_occurrence(p, now, timezone_name):
    """Date-only evidence has no observed clock time; legacy storage needs an anchor."""
    from zoneinfo import ZoneInfo
    zone = ZoneInfo(p.source_timezone or timezone_name)
    if p.occurred_on is not None:
        if p.occurred_at is not None:
            raise ValueError('Provide occurred_on OR occurred_at, not both')
        if p.occurred_on > now.astimezone(zone).date():
            raise ValueError('Actual activity date cannot be in the future')
        if p.metric is not None or p.value is not None:
            raise ValueError('Date-only activity cannot assert a timed measurement')
        # Existing non-null column is an indexing anchor, NOT an observed instant.
        return datetime.combine(p.occurred_on,time(12),zone),str(zone),{
            'occurrence_precision':'date','occurrence_date':p.occurred_on.isoformat(),
            'actual_occurred_at':None,'storage_time_is_anchor':True}
    occurred=p.occurred_at or now
    if occurred.tzinfo is None:raise ValueError('Activity occurrence requires a timezone offset')
    if p.status!='planned' and occurred>now:raise ValueError('Completed or started activity cannot occur in the future')
    return occurred,str(zone),{'occurrence_precision':'instant','actual_occurred_at':occurred.isoformat()}
class LifecycleParams(Params):
    event_id: str = Field(min_length=36,max_length=36)
    revision: int = Field(ge=0)
class CompletionParams(Params):
    commitment_id: str = Field(min_length=1,max_length=36)
    revision: int = Field(ge=1)
    completed_on: str | None = None
    evidence_event_id: str | None = Field(default=None,max_length=36)
    actual_start: datetime | None = None
    actual_end: datetime | None = None
    # Rolling-release compatibility only. Completion never changes these fields.
    title: str | None = None
    pillar: str | None = None
    start: datetime | None = None
    end: datetime | None = None
class RetryParams(Params):
    job_id: str = Field(min_length=36,max_length=36)
class RemovalParams(Params):
    commitment_id: str = Field(min_length=1,max_length=36)
    revision: int = Field(ge=1)
class WorkspaceParams(Params):
    resource_id: str = Field(min_length=10,max_length=150,pattern=r'^[A-Za-z0-9_-]+$')
    revision: str | None = None
    content: str | None = Field(default=None,max_length=4000)
    kind: Literal['document','sheet'] | None = None
    title: str | None = Field(default=None,max_length=200)

METRICS={
 'personal': {},
 'business': {'calls':'count','dials':'count','meetings':'count','opportunities':'count','closes':'count','revenue':'PKR'},
 'work': {'calls':'count','dials':'count','meetings':'count','discovery_attempts':'count','conversations':'count'},
 'health': {'sleep_duration':'hours','steps':'steps','workout_minutes':'minutes','recovery_minutes':'minutes','weight':'kg'},
 'learning': {'focused_minutes':'minutes','practice_minutes':'minutes'},
 'ca_studies': {'lecture_parts':'parts','lectures':'lectures','focused_minutes':'minutes','questions_solved':'count','revision_minutes':'minutes'}}

def seal_action_text(session,settings,submission_id,text,now):
    # Free-form text is encrypted before persistence; uncertainty never permits plaintext storage.
    from .envelope_delivery import seal_for_delivery
    ciphertext,checksum,recipient=seal_for_delivery(json.dumps({'raw_text':text,'occurred_at':now.isoformat()},ensure_ascii=False).encode(),settings)
    envelope=EncryptedEnvelope(user_id=settings.user_id,source='dashboard_action',
        **recipient,
        source_event_id=f'{settings.user_id}:{submission_id}:narrative',ciphertext=ciphertext,checksum=checksum,
        privacy_class=deterministic_privacy(text).value if deterministic_privacy(text)==PrivacyClass.LOCAL_ONLY else 'sensitive',
        status='awaiting_windows',expires_at=calculate_envelope_expiry(now,settings.envelope_retention_days,None,settings.envelope_vacation_max_days))
    session.add(envelope)
    session.flush()
    return envelope

def execute_typed_action(session,settings,operation,parameters,submission_id,confirmed):
    if not confirmed or not submission_id:
        raise ValueError('Preview confirmation and submission ID are required')
    from .owner_lock import lock_owner
    lock_owner(session,settings.user_id)
    from .permissions import authorize_action
    authorize_action(session,settings,operation,parameters)
    if operation=='prayer_correction_batch':
        from .permissions import require
        from .prayers import record
        require(session,settings,'corrections')
        items=parameters.get('items')
        if set(parameters)!={'items'} or not isinstance(items,list) or not 1<=len(items)<=5:raise ValueError('Invalid correction batch')
        with session.begin_nested():
            results=[record(session,settings,**item,source_id=submission_id+':'+str(index)) for index,item in enumerate(items)]
        return {'type':'prayer_corrected','message':'\n'.join(x['message'] for x in results)}
    if operation=='context_correct':
        from .personal_context import correct_statement
        return correct_statement(session,settings,parameters,submission_id)
    if operation == 'commitment_batch':
        items = parameters.get('items')
        if not isinstance(items,list) or not 1 <= len(items) <= 8:
            raise ValueError('A batch must contain one to eight actions')
        if any(item.get('operation') not in {'commitment_create','commitment_reschedule','commitment_cancel',
                'commitment_complete','commitment_remove'} for item in items):
            raise ValueError('Unsupported commitment batch operation')
        targets=[i.get('parameters',{}).get('commitment_id') for i in items if i.get('parameters',{}).get('commitment_id')]
        if len(targets)!=len(set(targets)):
            raise ValueError('Each batch action must address a distinct record')
        results = []
        with session.begin_nested():
            for index,item in enumerate(items):
                results.append(execute_typed_action(session,settings,item['operation'],item['parameters'],
                    f'{submission_id}:{index}',True))
        return {'type':'commitment_batch', 'results':results,
            'message':'\n'.join(result['message'] for result in results)}
    now=datetime.now(timezone.utc)
    clock=clock_metadata(session,settings)
    if operation in {'commitment_remove','commitment_restore'}:
        p=RemovalParams.model_validate(parameters)
        if operation=='commitment_remove':
            from .commitment_removal import remove
            return remove(session,settings,p.commitment_id,p.revision)
        from .commitment_archive import restore_commitment
        result=restore_commitment(session,settings,p.commitment_id,p.revision,confirmed=True)
        return {**result,'type':'commitment_restored','message':'Restored without new XP. Cancelled Calendar events and expired reminders are not recreated; schedule again if wanted.'}
    if operation=='canonical_correction':
        from ..schemas import SheetCorrectionIn
        from .corrections import apply_sheet_correction
        import uuid
        p=SheetCorrectionIn.model_validate({**parameters,'reason':'Confirmed owner correction',
            'correction_id':str(uuid.uuid5(uuid.NAMESPACE_URL,settings.user_id+':'+submission_id))})
        row,event,created=apply_sheet_correction(session,p,settings,source='telegram_correction')
        if row.status=='conflict':raise ActionConflict('Record changed; preview the current revision before correcting')
        return {'type':'canonical_correction','event_id':event.event_id if event else None,'created':created,
            'message':'Correction recorded. Original evidence and published reports are preserved; dashboard, Sheets and Obsidian projections are queued.'}
    if operation in {'workspace_register','workspace_document_append'}:
        import base64
        from ..crypto import encrypt_secret
        from .conversation_history import history_key, encrypt_history
        from .workspace import resources, _metadata
        p=WorkspaceParams.model_validate(parameters)
        meta=_metadata(session,settings,p.resource_id)
        if operation=='workspace_register':
            from ..models import Profile
            profile=session.get(Profile,settings.user_id)
            expected='application/vnd.google-apps.'+('document' if p.kind=='document' else 'spreadsheet')
            if not p.kind or meta.get('mimeType')!=expected or meta['name']!=p.title:
                raise ValueError('Registration changed; preview again')
            current=resources(session,settings)
            current=[r for r in current if r['id']!=p.resource_id]
            if len(current)>=20:raise ValueError('Workspace resource limit reached')
            current.append({'id':p.resource_id,'kind':p.kind,'title':p.title,'registered_by_owner':True})
            profile.profile_data={**profile.profile_data,'workspace_resources':current}
            return {'type':'workspace_registered','message':'Registered in the owner-only Ahsan OS workspace. No file content was changed.'}
        if not p.content or not p.revision or not any(r['id']==p.resource_id and r['kind']=='document' for r in resources(session,settings)):
            raise ValueError('Registered document, exact text and revision are required')
        encrypted=base64.b64encode(encrypt_history(json.dumps(p.model_dump()).encode(),settings)).decode()
        job=queue_projection(session,event_id=None,user_id=settings.user_id,target='workspace_document',job_type='confirmed_append',
            payload={'parameters_ciphertext':encrypted,'action_id':submission_id},dedupe_key=f'workspace-append:{settings.user_id}:{submission_id}')
        return {'type':'workspace_document_queued','message':'Confirmed and queued for online saving. Delivery is reported separately.','job_id':job.job_id}
    if operation=='commitment_complete':
        from .completion import complete_commitment
        p=CompletionParams.model_validate(parameters)
        return complete_commitment(session,settings,p.commitment_id,p.revision,timezone_name=clock['timezone'],
            completed_on=p.completed_on,evidence_event_id=p.evidence_event_id,
            actual_start=p.actual_start,actual_end=p.actual_end)
    if operation=='retry_job':
        p=RetryParams.model_validate(parameters)
        job=session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.job_id==p.job_id,
            (ProjectionOutbox.user_id==settings.user_id) | ProjectionOutbox.event_id.in_(select(Event.event_id).where(Event.user_id==settings.user_id))).with_for_update())
        if not job:raise ValueError('Job is unavailable')
        if job.status=='completed':return {'type':'job_retry','message':'Already completed; nothing was replayed.'}
        if job.status=='processing':raise ActionConflict('Job is already being processed')
        if job.last_error=='authorization_required' and job.target=='sheets':
            from ..connectors.google import verify_sheets_retry_access
            try:
                verify_sheets_retry_access(session,settings)
            except Exception:
                raise ActionConflict('Sheets access is not verified; reconnect or check permission before retrying') from None
            job.last_error=None
        if job.last_error in ('authorization_required','permission_denied','resource_not_found','calendar_conflict','delivery_unknown'):
            raise ActionConflict('Reconnect Google or resolve the calendar conflict first')
        job.status='pending';job.available_at=now;job.locked_at=None
        return {'type':'job_retry','message':'This job was queued for a safe retry; canonical records and XP were not re-created.'}
    if operation in ('archive','restore'):
        from .lifecycle import lifecycle_states
        p=LifecycleParams.model_validate(parameters)
        target=session.scalar(select(Event).where(Event.event_id==p.event_id,Event.user_id==settings.user_id).with_for_update())
        if not target or target.event_type.startswith(('privacy.','system.')):
            raise ValueError('Choose a user record, not a system receipt')
        seen=set()
        while target.supersedes_event_id:
            if target.event_id in seen:raise ValueError('Invalid revision chain')
            seen.add(target.event_id)
            target=session.scalar(select(Event).where(Event.event_id==target.supersedes_event_id,Event.user_id==settings.user_id).with_for_update())
            if not target:raise ValueError('Invalid source record')
        state=lifecycle_states(session,settings.user_id).get(target.event_id,{'revision':0,'archived':False})
        if state['revision']!=p.revision:raise ActionConflict('Lifecycle revision changed; reload the record')
        event,_=create_event(session,EventCreate(source='dashboard_command',source_event_id=f'{settings.user_id}:{submission_id}:lifecycle',
            event_type='privacy.'+operation,occurred_at_utc=now,source_timezone=clock['timezone'],operational_timezone=clock['timezone'],
            privacy_class=PrivacyClass.NON_SENSITIVE,payload={'target_event_id':target.event_id,'lifecycle_revision':state['revision']+1},confidence=1),settings)
        return {'type':operation,'event_id':target.event_id,'lifecycle_revision':state['revision']+1,
            'message':'Archived. Original evidence and XP are retained; restore is available.' if operation=='archive' else 'Restored without a new XP award.'}
    if operation=='log':
        p=LogParams.model_validate(parameters)
        occurred,activity_timezone,occurrence_metadata=activity_occurrence(p,now,clock['timezone'])
        existing=session.scalar(select(Event).where(Event.user_id==settings.user_id,Event.source=='dashboard_command',
            Event.source_event_id==f'{settings.user_id}:{submission_id}:log'))
        if existing:
            return {'type':'log_recorded','event_id':existing.event_id,'created':False,'message':'Already recorded; no duplicate XP.'}
        classification=deterministic_privacy(p.summary+' '+(p.evidence or ''))
        if p.status=='completed' and not (p.evidence and p.evidence.strip()):
            p.evidence=p.summary  # The owner's completion statement is self-reported evidence.
        if p.metric is not None and (p.metric not in METRICS[p.pillar] or p.value is None or not math.isfinite(p.value) or not 0<=p.value<=1_000_000_000):
            raise ValueError('Choose an approved measurement and nonnegative numeric value')
        if p.metric is None and p.value is not None:
            raise ValueError('A metric is required for numeric values')
        limits={'sleep_duration':24,'steps':200000,'weight':1000,'workout_minutes':1440,'recovery_minutes':1440,'focused_minutes':1440,'practice_minutes':1440,'revision_minutes':1440}
        if p.metric in limits and p.value>limits[p.metric]:
            raise ValueError('Measurement exceeds the permitted daily range')
        if p.status=='completed' and p.award_category=='capacity' and (
            p.pillar!='health' or p.metric not in {'workout_minutes','recovery_minutes'} or not p.value or p.value<=0):
            raise ValueError('Capacity requires completed exercise or recovery with a positive minutes measurement')
        envelope=seal_action_text(session,settings,submission_id,p.summary+'\nEvidence: '+(p.evidence or 'unknown'),now)
        private=classification==PrivacyClass.LOCAL_ONLY
        status=p.status
        # Only validated domain metadata is cloud-permitted, never the submitted narrative.
        payload={'safe_summary':f'{p.pillar} activity recorded; narrative retained encrypted.',
            'pillar':p.pillar,'status':status,'evidence':hashlib.sha256(p.evidence.encode()).hexdigest() if p.evidence else None,
            'evidence_kind':'self_reported','award_category':p.award_category,
            'measured':p.award_category=='capacity' and p.metric in {'workout_minutes','recovery_minutes'} and bool(p.value),
            'envelope_id':envelope.envelope_id,**occurrence_metadata}
        event,created=create_event(session,EventCreate(source='dashboard_command',source_event_id=f'{settings.user_id}:{submission_id}:log',
            event_type='plan.activity' if status=='planned' else (
                {'completion':'completion.verified','outcome':'outcome.achieved','capacity':'capacity.completed','review':'review.completed'}[p.award_category]
                if status=='completed' and not private else p.pillar+'.activity'),
            occurred_at_utc=occurred,source_timezone=activity_timezone,operational_timezone=activity_timezone,
            privacy_class=PrivacyClass.LOCAL_ONLY if private else PrivacyClass.NON_SENSITIVE,payload=payload,confidence=1),settings)
        if created and p.metric and status!='planned' and not private:
            session.add(Metric(event_id=event.event_id,metric_name=p.metric,value_number=Decimal(str(p.value)),unit=METRICS[p.pillar][p.metric],
                source='self_report',confidence=Decimal('1'),operational_date=event.operational_date,time_start_utc=occurred,time_end_utc=occurred,
                payload_hash=canonical_hash({'event_id':event.event_id,'name':p.metric,'value':p.value})))
        if created:
            for target in ('dashboard','sheets','obsidian'):
                queue_projection(session,event_id=event.event_id,target=target,job_type='event_projection',payload={'event_id':event.event_id},dedupe_key=f'event:{event.event_id}:{target}')
        from .scoring import xp_receipt
        credit=xp_receipt(session,event)
        return {'type':'log_recorded','event_id':event.event_id,'created':created,
            'occurred_on':p.occurred_on.isoformat() if p.occurred_on else None,
            'occurred_at':None if p.occurred_on else occurred.isoformat(),
            'occurrence_precision':occurrence_metadata['occurrence_precision'],
            'message':'Recorded. '+credit+' Free-form details are encrypted for Obsidian.'}
    if operation not in ('commitment_create','commitment_approve','commitment_reschedule','commitment_complete','commitment_cancel'):
        raise ValueError('Unsupported typed operation')
    p=CommitmentParams.model_validate(parameters)
    if deterministic_privacy(p.title)!=PrivacyClass.NON_SENSITIVE:
        raise ValueError('Use a non-sensitive calendar title; keep private details in Telegram private workflows')
    existing=None
    if operation!='commitment_create':
        existing=session.scalar(select(Commitment).join(Event,Event.event_id==Commitment.event_id).where(
            Commitment.commitment_id==p.commitment_id,Event.user_id==settings.user_id).with_for_update())
        if existing is None or existing.archived_at: raise ValueError('Commitment is unavailable')
        if existing.revision!=p.revision: raise ActionConflict('Commitment changed; reload before confirming')
        if existing.status in ('completed','cancelled'):
            raise ActionConflict('Closed commitments cannot be rescheduled or completed again')
    if operation=='commitment_cancel':
        existing.status='cancelled';existing.revision+=1;existing.updated_at=now
        queue_projection(session,event_id=existing.event_id,target='calendar',job_type='calendar_cancel',
            payload={'commitment_id':existing.commitment_id},dedupe_key=f'commitment:{existing.commitment_id}:cancel:{existing.revision}')
        return {'type':'commitment_cancelled','commitment_id':existing.commitment_id,
            'message':'Cancelled. History is retained; Calendar cancellation is queued.'}
    if operation=='commitment_complete':
        evidence=session.scalar(select(Event).where(Event.event_id==p.evidence_event_id,Event.user_id==settings.user_id,
            Event.privacy_class!='local_only'))
        if not evidence or not evidence.event_type.startswith('completion.') or evidence.payload.get('status')!='completed':
            raise ValueError('Choose an existing evidence-backed completion event')
        existing.status='completed';existing.evidence_event_id=evidence.event_id;existing.revision+=1;existing.updated_at=now
        return {'type':'commitment_completed','commitment_id':existing.commitment_id,'message':'Completed using linked evidence. No duplicate XP award.'}
    if bool(p.start)!=bool(p.end): raise ValueError('Provide both start and end, or leave both empty for a proposal')
    if operation!='commitment_create' and not p.start: raise ValueError('Approval and rescheduling require a slot')
    if p.start:
        if p.start.tzinfo is None or p.end.tzinfo is None: raise ValueError('Calendar times require a timezone offset')
        if p.end<=p.start or (p.end-p.start).total_seconds()>86400: raise ValueError('Invalid calendar duration')
        conflicts=list(session.scalars(select(Commitment).join(Event,Event.event_id==Commitment.event_id).where(
            Event.user_id==settings.user_id,Commitment.archived_at.is_(None),Commitment.status.in_(['confirmed','in_progress']),
            Commitment.scheduled_start_utc<p.end,Commitment.scheduled_end_utc>p.start,
            Commitment.commitment_id!=(p.commitment_id or ''))))
        if conflicts: raise ActionConflict('Selected slot overlaps an existing commitment')
    event,_=create_event(session,EventCreate(source='dashboard_command',source_event_id=f'{settings.user_id}:{submission_id}:commitment',
        event_type='plan.commitment',occurred_at_utc=now,source_timezone=clock['timezone'],operational_timezone=clock['timezone'],
        privacy_class=PrivacyClass.NON_SENSITIVE,payload={'safe_summary':'Confirmed commitment operation','pillar':p.pillar,'status':'planned'},confidence=1),settings)
    if not existing:
        prior=session.scalar(select(Commitment).where(Commitment.event_id==event.event_id))
        if prior:
            return {'type':operation,'commitment_id':prior.commitment_id,'revision':prior.revision,
                'message':'Already saved; no duplicate commitment or Calendar entry.'}
    row=existing or Commitment(event_id=event.event_id,title=p.title,pillar=p.pillar,status='proposed')
    if not existing: session.add(row)
    else: row.revision+=1
    row.title=p.title;row.pillar=p.pillar;row.scheduled_start_utc=p.start;row.scheduled_end_utc=p.end
    # This service is reached only after explicit confirmation. No slot means
    # a confirmed intention, not an unapproved proposal or a Calendar booking.
    row.status='confirmed';row.updated_at=now
    session.flush()
    calendar_job=None
    if p.start:
        calendar_job=queue_projection(session,event_id=event.event_id,target='calendar',job_type='calendar_upsert',
            payload={'commitment_id':row.commitment_id},dedupe_key=f'commitment:{row.commitment_id}:revision:{row.revision}')
    return {'type':operation,'commitment_id':row.commitment_id,'revision':row.revision,'delivery_job_id':calendar_job.job_id if calendar_job else None,
        'message':p.title+': saved as a confirmed commitment. Calendar synchronization is queued.' if p.start else p.title+': saved as a confirmed, unscheduled commitment. No Calendar event was created.'}
