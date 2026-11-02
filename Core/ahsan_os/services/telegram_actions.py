"""Owner-bound conversational previews using the same confirmed action contract."""
import base64
import json
from datetime import datetime, timedelta, timezone
from sqlalchemy import select
from ..crypto import encrypt_secret, decrypt_secret
from ..models import CoachAction, Commitment, Event, ProjectionOutbox, Profile, utc_now
import re
from zoneinfo import ZoneInfo
from ..schemas import EventCreate, PrivacyClass
from ..operational_time import ensure_aware
from .conversation_history import history_key, encrypt_history, decrypt_history
from .actions import execute_typed_action, ActionConflict, CommitmentParams
from .event_store import create_event, canonical_hash


def pending_action(session,settings):
    return session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,
        CoachAction.action_type=='telegram_change',CoachAction.status.in_(['draft','proposed']))
        .order_by(CoachAction.created_at.desc()).limit(1))


def action_data(action,settings):
    if not action or datetime.fromisoformat(action.proposal['expires_at'])<utc_now():
        return None
    data=json.loads(decrypt_history(base64.b64decode(action.proposal['ciphertext']),settings))
    if canonical_hash(data)!=action.proposal['fingerprint']:
        return None
    if action.user_id != settings.user_id:
        return None
    return data


def _owned_commitment(session,settings,identity):
    return session.scalar(select(Commitment).join(Event,Event.event_id==Commitment.event_id).where(
        Event.user_id==settings.user_id,Commitment.archived_at.is_(None),Commitment.commitment_id==identity).with_for_update())


def _preview_delivery(session,settings,action,reply_id=None):
    ids=action.proposal.get('preview_delivery_job_ids',[])+[action.proposal.get('preview_delivery_job_id')]
    for identity in reversed(list(dict.fromkeys(ids))):
        job=session.get(ProjectionOutbox,identity) if identity else None
        if (job and job.user_id==settings.user_id and job.target=='telegram' and job.status=='completed'
                and (not reply_id or reply_id in job.payload.get('message_ids',[]))):return job
    return None


def normalized_creation_hint(interpretation,text,message):
    """Typed creation beats explanatory prose, never an explicit conflicting op.

This is a routing hint only. The normal preview/owner/revision/confirmation
services still apply; no action is executed by this helper.
"""
    if interpretation.requested_action in {'complete','completion','commitment_complete','remove','delete','commitment_remove',
            'commitment_cancel','cancel','obsidian_save','undo','archive','undo_last_log','schedule','reschedule','commitment_schedule','commitment_reschedule'}:
        return interpretation
    actions=interpretation.actions
    if not actions or len(actions)!=len(interpretation.commitments) or message.get('forward_origin') is not None or message.get('forward_from') is not None:
        return interpretation
    from .commitment_dialogue import _owner_span
    for action,item in zip(actions,interpretation.commitments):
        if action.operation!='commitment_create' or item.status=='completed' or not _owner_span(text,action.source_span):return interpretation
        if (action.target or item.title).casefold()!=item.title.casefold() or item.title.casefold() not in action.source_span.casefold():return interpretation
        if not re.search(r'\b(?:add|create|plan|intend|will|going to|want to|need to)\b',action.source_span,re.I):return interpretation
    return interpretation.model_copy(update={'requested_action':'commitment_create'})


def preview_action(session,settings,source_event_id,interpretation,*,owner_text=None,message=None):
    if owner_text is not None:
        interpretation=normalized_creation_hint(interpretation,owner_text,message or {})
    requested=interpretation.requested_action
    if requested not in {None,'create','add','plan','commitment_create','create_commitment',
            'schedule','commitment_schedule','reschedule','commitment_reschedule','undo','archive','undo_last_log'}:
        return None,'That request is not commitment creation. Please identify the existing item and requested operation; no new commitment was created.'
    if any(c.status=='completed' for c in interpretation.commitments):
        return None,'Completion must address an existing item. No replacement commitment was created.'
    if requested in {'schedule','reschedule','commitment_reschedule','commitment_schedule'} and len(interpretation.commitments)!=1:
        return None,'Those changes need existing record targets. No new commitments were created.'
    from .turn_accounting import claim
    waiting=pending_action(session,settings)
    waiting_data=action_data(waiting,settings) if waiting else None
    if waiting_data and waiting_data.get('operation') in {'prayer_correction_batch','context_correct'}:
        return None,'A correction preview is waiting. Confirm or cancel that exact correction first. The new plan remains an encrypted, unexecuted draft.'
    allowed=[];overflow=False
    for item in interpretation.commitments:
        if claim(session,settings,source_event_id,'proposal:'+canonical_hash(item.model_dump(mode='json')),
                draft=item.model_dump_json()):allowed.append(item)
        else:overflow=True
    if interpretation.commitments and not allowed:
        return None,'Eight-action limit reached. The remaining proposals are retained encrypted and unexecuted; no Calendar changes were made.'
    action,text=_preview_action(session,settings,source_event_id,interpretation.model_copy(update={'commitments':allowed}))
    if action:
        from .commitment_dialogue import record_outcome
        data=action_data(action,settings)
        if data:record_outcome(session,settings,source_event_id,data['operation'],preview_id=action.action_id)
    if overflow:text+='\nAdditional proposals exceed the eight-action limit and remain encrypted, unexecuted drafts.'
    return action,text


def _preview_action(session,settings,source_event_id,interpretation):
    if interpretation.requested_action in {'undo','archive','undo_last_log'}:
        from .lifecycle import archived_ids,lifecycle_states
        hidden=archived_ids(session,settings.user_id)
        row=session.scalar(select(Event).where(Event.user_id==settings.user_id,Event.source=='telegram',
            ~Event.event_type.startswith('privacy.'),~Event.event_type.startswith('system.'),
            Event.event_id.not_in(hidden) if hidden else True).order_by(Event.created_at.desc()).limit(1))
        if not row:return None,'There is no current Telegram log to undo.'
        revision=lifecycle_states(session,settings.user_id).get(row.event_id,{}).get('revision',0)
        data={'operation':'archive','parameters':{'event_id':row.event_id,'revision':revision}}
        action=CoachAction(user_id=settings.user_id,action_type='telegram_change',status='proposed',
            idempotency_key=source_event_id,proposal={'ciphertext':base64.b64encode(encrypt_history(json.dumps(data).encode(),settings)).decode(),
            'operation_contract':1,
            'fingerprint':canonical_hash(data),'expires_at':(utc_now()+timedelta(minutes=30)).isoformat()})
        session.add(action);session.flush()
        return action,'Undo preview: archive the Telegram log from '+row.operational_date.isoformat()+\
            ' ('+row.event_type+'). History is recoverable and closed reports remain unchanged. Reply confirm or cancel.'
    previous=pending_action(session,settings)
    previous_data=action_data(previous,settings) if previous else None
    if not interpretation.commitments:
        return None,'Which activity should I schedule or change?'
    if len(interpretation.commitments)>8:
        return None,'There are more than eight proposed actions. Nothing changed; please split them into smaller batches.'
    if len(interpretation.commitments)>1:
        from .permissions import policy_fingerprint
        items=[];descriptions=[]
        for item in interpretation.commitments:
            p=CommitmentParams(title=item.title,pillar=item.pillar or 'personal',
                start=item.scheduled_start,end=item.scheduled_end)
            if bool(p.start)!=bool(p.end) or (p.start and (not p.start.tzinfo or not p.end.tzinfo or p.end<=p.start or (p.end-p.start).total_seconds()>86400)):
                return None,'One proposed activity has incomplete or invalid times. Please clarify those times; nothing changed.'
            parameters=p.model_dump(mode='json',exclude_none=True)
            items.append({'operation':'commitment_create','parameters':parameters})
            descriptions.append('• '+p.title+(' — '+p.start.isoformat()+' → '+p.end.isoformat()+'; Calendar synchronization will be queued' if p.start else ' — unscheduled; no Calendar event'))
        data={'operation':'commitment_batch','parameters':{'items':items}}
        if previous and previous.status=='proposed' and previous.proposal.get('operation_contract')==1 and previous_data==data:
            return previous,'This exact batch is already waiting:\n'+'\n'.join(descriptions)+'\nConfirm it within the original expiry, or cancel.'
        action=CoachAction(user_id=settings.user_id,action_type='telegram_change',status='proposed',idempotency_key=source_event_id,
            proposal={'ciphertext':base64.b64encode(encrypt_history(json.dumps(data).encode(),settings)).decode(),
                'operation_contract':1,
                'fingerprint':canonical_hash(data),'policy_fingerprint':policy_fingerprint(session,settings),
                'expires_at':(utc_now()+timedelta(minutes=30)).isoformat()})
        if previous:previous.status='superseded'
        session.add(action);session.flush()
        return action,'Commitment preview (not saved yet):\n'+'\n'.join(descriptions)+'\nConfirm this exact batch within 30 minutes, or cancel.'
    item=interpretation.commitments[0]
    operation='commitment_reschedule' if interpretation.requested_action in {'schedule','reschedule','commitment_reschedule','commitment_schedule'} else 'commitment_create'
    parameters={'title':item.title,'pillar':item.pillar,
        'start':item.scheduled_start.isoformat() if item.scheduled_start else None,
        'end':item.scheduled_end.isoformat() if item.scheduled_end else None}
    if (previous_data and previous.status=='draft' and previous_data['operation'] in {'commitment_create','commitment_reschedule'}
            and previous_data['parameters'].get('title','').casefold()==item.title.casefold()):
        old=previous_data['parameters']
        parameters={**old,**{k:v for k,v in parameters.items() if v is not None}}
        operation=previous_data['operation']
    if operation=='commitment_reschedule':
        rows=list(session.scalars(select(Commitment).join(Event,Event.event_id==Commitment.event_id).where(
            Event.user_id==settings.user_id,Commitment.archived_at.is_(None),Commitment.title==parameters['title'],Commitment.status.in_(['proposed','confirmed','in_progress']))))
        if len(rows)!=1:
            return None,'Which commitment should I reschedule? Please use its title.'
        parameters.update(commitment_id=rows[0].commitment_id,revision=rows[0].revision,pillar=rows[0].pillar)
    p=CommitmentParams.model_validate(parameters)
    wants_slot=operation=='commitment_reschedule' or interpretation.requested_action in {'schedule','commitment_schedule','reschedule','commitment_reschedule'}
    complete=(not p.start and not p.end and not wants_slot) or bool(p.start and p.end and p.start.tzinfo and p.end.tzinfo)
    if p.start and p.end and (p.end<=p.start or (p.end-p.start).total_seconds()>86400):
        return None,'What start and end time should I use? The proposed duration is invalid.'
    data={'operation':operation,'parameters':parameters}
    if previous and previous.status=='proposed' and previous.proposal.get('operation_contract')==1 and previous_data==data:
        return previous,'This exact preview is already waiting: '+p.title+('. '+p.start.isoformat()+' → '+p.end.isoformat() if p.start else ' — unscheduled; no Calendar event')+'. Confirm within the original expiry, or cancel.'
    encrypted=base64.b64encode(encrypt_history(json.dumps(data).encode(),settings)).decode()
    from .permissions import policy_fingerprint
    action=CoachAction(user_id=settings.user_id,action_type='telegram_change',
        idempotency_key=source_event_id,status='proposed' if complete else 'draft',
        proposal={'ciphertext':encrypted,'fingerprint':canonical_hash(data),
                  'operation_contract':1,
                  'policy_fingerprint':policy_fingerprint(session,settings),
                  'expires_at':(utc_now()+timedelta(minutes=30 if complete else 4320)).isoformat()})
    if previous:
        previous.status='superseded'
    session.add(action);session.flush()
    if not complete:
        return action,'For '+p.title+', what date, start time and duration should I use?'
    if not p.start:
        return action,'Commitment preview: '+p.title+'\nUnscheduled; no Calendar event will be created. Reply confirm within 30 minutes, or cancel.'
    return action,'Schedule preview: '+p.title+'\n'+p.start.isoformat()+' → '+p.end.isoformat()+\
        '\nI will check conflicts and queue Google Calendar synchronization. Reply confirm or cancel.'


def removal_request(session,settings,message,text,source_id):
    if getattr(settings,'telegram_operation_state_enabled',False):
        from .commitment_dialogue import handle
        return handle(session,settings,message,text,source_id,settings.operational_timezone)
    match=re.fullmatch(r'(?:/delete|/remove|delete(?: commitment)?|remove(?: commitment)?|restore(?: commitment)?)\s+(.+)',text.strip(),re.I)
    if not match:return None
    restore=text.strip().lower().startswith('restore')
    title=match[1].strip().strip('"“”').rstrip('.!')
    rows=list(session.scalars(select(Commitment).join(Event,Event.event_id==Commitment.event_id).where(
        Event.user_id==settings.user_id,Commitment.archived_at.is_not(None) if restore else Commitment.archived_at.is_(None))))
    exact=[r for r in rows if r.title.casefold()==title.casefold() or r.commitment_id==title]
    matches=exact or [r for r in rows if title.casefold() in r.title.casefold()]
    if title.lower() in {'this','this one','that','that one'} and not restore:
        target=reminder_target(session,settings,message,text)
        matches=[target] if target else []
    if len(matches)!=1:return 'Which exact commitment should I '+('restore' if restore else 'remove')+'? Include its title, or reply to its reminder. Nothing changed.'
    from .assistant_actions import preview_structured
    return preview_structured(session,settings,source_id,text,{'operation':'commitment_restore' if restore else 'commitment_remove','target_id':matches[0].commitment_id})


def _batch_confirmation(session,settings,text,message,source_id):
    """No model authorizes writes; all bindings are resolved from owner records."""
    from .confirmation_candidate import assess
    from .owner_lock import lock_owner
    from .permissions import policy_fingerprint
    lock_owner(session,settings.user_id)
    message=message or {}
    if message.get('forward_origin') or message.get('forward_from') or message.get('external_reply'):
        return 'Please confirm directly in reply to the exact preview. Nothing changed.'
    reply_id=(message.get('reply_to_message') or {}).get('message_id')
    action=None
    if reply_id:
        candidates=list(session.scalars(select(CoachAction).where(CoachAction.user_id==settings.user_id,
            CoachAction.action_type=='telegram_change',CoachAction.status.in_(['proposed','draft','completed']))
            .order_by(CoachAction.created_at.desc()).limit(64)))
        for candidate in candidates:
            job=_preview_delivery(session,settings,candidate,reply_id)
            if (job and job.user_id==settings.user_id and job.target=='telegram' and job.status=='completed'
                    and reply_id in job.payload.get('message_ids',[])):
                action=candidate;break
    else:
        action=pending_action(session,settings)
    if not action:
        return 'I could not identify that exact pending batch. Reply to its preview; nothing changed.'
    job=_preview_delivery(session,settings,action,reply_id)
    exact=bool(reply_id and job and job.user_id==settings.user_id and job.status=='completed'
        and job.target=='telegram' and reply_id in job.payload.get('message_ids',[]))
    if not reply_id:
        from .conversation_history import owned_conversations
        latest=session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,
            ProjectionOutbox.target=='telegram',ProjectionOutbox.status=='completed')
            .order_by(ProjectionOutbox.completed_at.desc()).limit(1))
        turn=next(iter(owned_conversations(session,settings.user_id,1)),None)
        exact=bool(job and job.user_id==settings.user_id and job.target=='telegram' and job.status=='completed'
            and latest and latest.job_id==job.job_id and turn and turn.role=='assistant'
            and turn.source_event_id in {action.idempotency_key,action.proposal.get('context_source_id')})
    if not exact:
        return 'Please reply to the exact batch preview to confirm it. Nothing changed.'
    try:
        # Receipt retrieval is not a new authorization and does not extend expiry.
        data=json.loads(decrypt_history(base64.b64decode(action.proposal['ciphertext']),settings))
        valid=canonical_hash(data)==action.proposal['fingerprint']
        expires=ensure_aware(datetime.fromisoformat(action.proposal['expires_at']))
    except (ValueError,KeyError,TypeError):
        return 'That preview cannot be verified. Request a new preview; nothing changed.'
    if not valid:
        return 'That preview changed. Request a new preview; nothing changed.'
    if action.status=='completed':
        result=action.proposal.get('result') or {}
        return 'This exact batch was already confirmed. No duplicate actions were created.\n'+result.get('message','Its original receipt is retained.')
    if settings.telegram_operation_state_enabled and action.proposal.get('operation_contract')!=1:
        return 'That legacy preview lacks the current operation binding. Please request a fresh preview; nothing changed.'
    permissions_match=action.proposal.get('policy_fingerprint')==policy_fingerprint(session,settings)
    decision=assess(text,data,exact_context=exact,owner_matches=action.user_id==settings.user_id,
        unexpired=expires>=utc_now(),permissions_match=permissions_match,revisions_match=True,
        fingerprint_matches=valid)
    if decision=='clarify' or action.status!='proposed':
        return 'That batch needs a current, complete preview with unchanged permissions. Nothing changed.'
    if decision=='revised_preview_required':
        # This changes the payload. Preserve the original and require approval of
        # exactly one new unscheduled preview, rather than silently executing it.
        from .assistant_actions import store_preview
        items=[{'operation':item['operation'],'parameters':{k:v for k,v in item['parameters'].items()
            if k not in {'start','end'}}} for item in data['parameters']['items']]
        identity=source_id or 'unscheduled:'+action.action_id
        descriptions=['• '+item['parameters']['title']+' — unscheduled; no Calendar event' for item in items]
        return store_preview(session,settings,identity,'commitment_batch',{'items':items},
            'Removing the original times changes the batch. Please confirm this revised unscheduled preview:\n'+'\n'.join(descriptions))
    if decision!='same_preview_confirmation_candidate':
        return 'Please clarify which batch you want to confirm. Nothing changed.'
    try:
        result=execute_typed_action(session,settings,data['operation'],data['parameters'],action.action_id,True)
    except (ValueError,ActionConflict):
        return 'The records or permissions changed. Please request a current preview; nothing changed.'
    action.status='completed';action.confirmed_at=utc_now()
    action.proposal={**action.proposal,'result':result}
    if source_id:
        from .commitment_dialogue import record_outcome
        record_outcome(session,settings,source_id,data['operation'],results=result.get('results') or [result],preview_id=action.action_id)
    return result['message']


def handle_confirmation(session,settings,text,message=None,source_id=None):
    if getattr(settings,'telegram_natural_batch_confirmation_enabled',False):
        from .confirmation_candidate import language
        if language(text) is not None:
            return _batch_confirmation(session,settings,text,message,source_id)
    direct={'confirm','confirm it','approve','cancel','cancel it','leave it','leave it as it is','keep it as is','never mind','nevermind'}
    natural={'yes, do both','yes do both','yes, do it','yes do it','yes, go ahead','yes go ahead','confirm both'}
    lower=text.strip().lower().rstrip('.!')
    if lower not in direct | natural:
        return None
    from .owner_lock import lock_owner
    lock_owner(session,settings.user_id)
    if any((message or {}).get(k) for k in ('forward_origin','forward_from','external_reply')):
        return 'Please confirm directly against your exact preview. Nothing changed.'
    action=pending_action(session,settings)
    reply_id=((message or {}).get('reply_to_message') or {}).get('message_id')
    if reply_id and settings.telegram_operation_state_enabled:
        action=None
        for candidate in session.scalars(select(CoachAction).where(CoachAction.user_id==settings.user_id,
            CoachAction.action_type=='telegram_change',CoachAction.status.in_(['proposed','draft','completed']))
            .order_by(CoachAction.created_at.desc()).limit(64)):
            job=_preview_delivery(session,settings,candidate,reply_id)
            if job and job.user_id==settings.user_id and job.target=='telegram' and job.status=='completed' and reply_id in job.payload.get('message_ids',[]):
                action=candidate;break
        if not action:return 'That reply does not identify a verified preview. Nothing changed.'
        if action.status=='completed':return 'Already confirmed; no duplicate change.\n'+(action.proposal.get('result') or {}).get('message','The original receipt is retained.')
    if not action:return None
    if settings.telegram_operation_state_enabled and action.proposal.get('operation_contract')!=1:
        return 'That legacy preview lacks the current operation binding. Please request a fresh preview; nothing changed.'
    if lower in natural or settings.telegram_operation_state_enabled:
        reply_id=((message or {}).get('reply_to_message') or {}).get('message_id')
        job_id=action.proposal.get('preview_delivery_job_id')
        delivery=_preview_delivery(session,settings,action,reply_id)
        exact_reply=bool(reply_id and delivery and delivery.user_id==settings.user_id and delivery.target=='telegram'
            and delivery.status=='completed' and reply_id in delivery.payload.get('message_ids',[]))
        latest=session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,
            ProjectionOutbox.target=='telegram',ProjectionOutbox.status=='completed').order_by(ProjectionOutbox.completed_at.desc()).limit(1))
        from .conversation_history import owned_conversations
        latest_turn=next((r for r in owned_conversations(session,settings.user_id,1)),None)
        continuous=bool(not reply_id and delivery and delivery.user_id==settings.user_id and delivery.target=='telegram'
            and delivery.status=='completed' and latest and latest.job_id==delivery.job_id and latest_turn
            and latest_turn.role=='assistant' and latest_turn.source_event_id in {action.idempotency_key,action.proposal.get('context_source_id')})
        if not (exact_reply or continuous):
            return 'Please reply to the exact preview to confirm it. Nothing changed.'
    from .permissions import policy_fingerprint, policy
    if ((action.proposal.get('policy_fingerprint') and action.proposal['policy_fingerprint'] != policy_fingerprint(session,settings))
            or (not action.proposal.get('policy_fingerprint') and policy(session,settings).version>1)):
        action.status='expired'
        return 'Your permissions changed. Please request a new preview; nothing changed.'
    data=action_data(action,settings)
    if not data:
        action.status='expired'
        return 'That preview expired. Please send the request again.'
    if lower.startswith('cancel') or lower in {'leave it','leave it as it is','keep it as is','never mind','nevermind'}:
        action.status='cancelled'
        return 'Preview cancelled. No records were changed.'
    if action.status!='proposed':
        return 'That change still needs clarification. Please answer its pending question before confirming.'
    try:
        result=execute_typed_action(session,settings,data['operation'],data['parameters'],action.action_id,True)
    except (ValueError,ActionConflict):
        return 'The record, permissions or timing changed. Nothing in this action was applied; request a current preview.'
    action.status='completed';action.confirmed_at=utc_now()
    action.proposal={**action.proposal,'result':result}
    if source_id:
        from .commitment_dialogue import record_outcome
        record_outcome(session,settings,source_id,data['operation'],results=result.get('results') or [result],preview_id=action.action_id)
    if data['parameters'].get('commitment_id'):
        mark_cleanup_reviewed(session,settings,data['parameters']['commitment_id'])
    return result['message']


def reminder_target(session,settings,message,text):
    jobs=list(session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,
        ProjectionOutbox.target=='telegram',ProjectionOutbox.status=='completed')
        .order_by(ProjectionOutbox.completed_at.desc()).limit(12)))
    reply_id=(message.get('reply_to_message') or {}).get('message_id')
    for job in jobs:
        if not reply_id and (not job.completed_at or utc_now()-ensure_aware(job.completed_at)>timedelta(hours=24)):
            continue
        if reply_id and reply_id not in job.payload.get('message_ids',[]):continue
        identity=job.payload.get('commitment_id')
        if identity:
            row=_owned_commitment(session,settings,identity)
            if row and (reply_id or row.title.lower() in text.lower()):return row
        ids=job.payload.get('review_commitment_ids') or []
        if len(ids)==1 and reply_id:return _owned_commitment(session,settings,ids[0])
        for identity in ids:
            row=_owned_commitment(session,settings,identity)
            if row and row.title.lower() in text.lower():return row
        if reply_id:break
    return None


def mark_cleanup_reviewed(session, settings, identity):
    profile=session.get(Profile,settings.user_id)
    state=(profile.profile_data or {}).get('commitment_cleanup') if profile else None
    if state and identity in state['ids']:
        profile.profile_data={**profile.profile_data,'commitment_cleanup':{**state,
            'reviewed':sorted(set(state.get('reviewed',[])+[identity]))}}


def handle_commitment_reply(session,settings,message,text,source_event_id,timezone_name):
    lower=text.strip().lower()
    profile=session.get(Profile,settings.user_id)
    pending=(profile.profile_data or {}).get('pending_completion_id') if profile else None
    date_match=re.search(r'\b(\d{4}-\d{2}-\d{2})\b',text)
    if pending and date_match:
        row=_owned_commitment(session,settings,pending)
    elif lower.startswith(('done','completed','skip','later','cancel','schedule','reschedule')):
        row=reminder_target(session,settings,message,text)
    else:return None
    if not row:
        return 'Which commitment do you mean? Reply to its reminder or include its title.' if lower in {'done','completed','skip','later','cancel','schedule','reschedule'} else None
    if row.status in {'completed','cancelled'}:
        return 'That commitment is already '+row.status+'. No duplicate event or XP was created.'
    if lower.startswith(('cancel','skip')):
        data={'operation':'commitment_cancel','parameters':{'commitment_id':row.commitment_id,
            'title':row.title,'pillar':row.pillar,'revision':row.revision}}
        from .assistant_actions import store_preview
        return store_preview(session,settings,source_event_id,data['operation'],data['parameters'],
            'Cancel preview: '+row.title+'. Its history is retained.')
    if lower.startswith(('schedule','reschedule')):
        data={'operation':'commitment_reschedule','parameters':{'commitment_id':row.commitment_id,
            'title':row.title,'pillar':row.pillar,'revision':row.revision,'start':None,'end':None}}
        from .permissions import policy_fingerprint
        session.add(CoachAction(user_id=settings.user_id,action_type='telegram_change',status='draft',
            idempotency_key=source_event_id,proposal={'ciphertext':base64.b64encode(encrypt_history(json.dumps(data).encode(),settings)).decode(),
                'operation_contract':1,'policy_fingerprint':policy_fingerprint(session,settings),
                'fingerprint':canonical_hash(data),'expires_at':(utc_now()+timedelta(minutes=30)).isoformat()}))
        return 'For '+row.title+', what date, start time and duration should I propose? Nothing is scheduled yet.'
    if lower.startswith('later'):
        # Only the follow-up is deferred; a calendar slot is never silently moved.
        if row.status=='confirmed':return 'What new date and time should I propose for '+row.title+'?'
        snoozes=(profile.profile_data or {}).get('commitment_snoozes',{})
        profile.profile_data={**profile.profile_data,'commitment_snoozes':{**snoozes,row.commitment_id:(utc_now()+timedelta(hours=24)).isoformat()}}
        mark_cleanup_reviewed(session,settings,row.commitment_id)
        return 'I’ll leave '+row.title+' for tomorrow’s commitment review. Its history is retained.'
    from .completion import complete_commitment, CompletionDateRequired
    if date_match:
        try:
            if datetime.fromisoformat(date_match.group(1)).date()>utc_now().astimezone(ZoneInfo(timezone_name)).date():raise ValueError()
        except ValueError:
            return 'What was the actual completion date? Choose Today, Yesterday or YYYY-MM-DD.'
    try:
        receipt=complete_commitment(session,settings,row.commitment_id,row.revision,timezone_name=timezone_name,
            completed_on=date_match.group(1) if date_match else None,now=utc_now())
    except CompletionDateRequired:
        profile.profile_data={**profile.profile_data,'completion_draft':{'items':[{'id':row.commitment_id,'revision':row.revision}],
            'expires_at':(utc_now()+timedelta(days=3)).isoformat()}}
        return 'When did you complete '+row.title+'? Reply Today, Yesterday or YYYY-MM-DD. Your draft is saved.'
    except ValueError:
        return 'The completion date or record needs review. Nothing was changed.'
    profile.profile_data={k:v for k,v in profile.profile_data.items() if k!='pending_completion_id'}
    mark_cleanup_reviewed(session,settings,row.commitment_id)
    return 'Completed '+row.title+'. '+receipt['message']
