"""Model output can propose a change, never authorize or execute it."""
import base64
import json
import re
from datetime import datetime, timedelta
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from ..crypto import encrypt_secret
from ..models import CoachAction, Commitment, Event, utc_now
from .conversation_history import history_key, encrypt_history
from .event_store import canonical_hash


class ActionProposal(BaseModel):
    model_config=ConfigDict(extra='forbid')
    operation: Literal['commitment_create','commitment_reschedule','commitment_complete','commitment_cancel','commitment_remove','commitment_restore','workspace_document_append','canonical_correction','obsidian_save']
    target_id: str | None = None
    title: str | None = Field(default=None,max_length=200)
    pillar: Literal['personal','business','health','learning','ca_studies'] | None = None
    start: str | None = None
    end: str | None = None
    content: str | None = Field(default=None,max_length=4000)
    metric: str | None = Field(default=None,max_length=128)
    value: float | None = None
    actual_start: str | None = None
    actual_end: str | None = None


def change_requested(text):
    # Request authority comes only from the current owner message. Retrieved
    # text cannot even open a mutation preview for an unrelated read question.
    # This is only an inexpensive routing hint, never an authorization test.
    return bool(re.match(r'^(?:(?:please|can you|could you|would you|i want you to|i need you to)\s+)*(?:schedule|reschedule|move|cancel|delete|remove|restore|append|add|write|update|edit|save|correct)\b',text.strip(),re.I))


def store_preview(session,settings,source_id,operation,parameters,description):
    from .owner_lock import lock_owner
    lock_owner(session,settings.user_id)
    from .permissions import policy_fingerprint
    from .telegram_actions import pending_action
    old=pending_action(session,settings)
    data={'operation':operation,'parameters':parameters}
    from .telegram_actions import action_data
    if old and old.status=='proposed' and old.proposal.get('operation_contract')==1 and action_data(old,settings)==data:
        from .commitment_dialogue import record_outcome
        record_outcome(session,settings,source_id,operation,preview_id=old.action_id)
        return description+'\nThis exact preview is already waiting. Confirm it within its original expiry, or cancel.'
    if old:old.status='superseded'
    action=CoachAction(user_id=settings.user_id,action_type='telegram_change',status='proposed',idempotency_key=source_id,
        proposal={'ciphertext':base64.b64encode(encrypt_history(json.dumps(data).encode(),settings)).decode(),
            'operation_contract':1,
            'fingerprint':canonical_hash(data),'policy_fingerprint':policy_fingerprint(session,settings),
            'expires_at':(utc_now()+timedelta(minutes=30)).isoformat()})
    session.add(action);session.flush()
    from .commitment_dialogue import record_outcome
    record_outcome(session,settings,source_id,operation,preview_id=action.action_id)
    return description+'\nNothing changed yet. Reply confirm within 30 minutes, or cancel.'


def preview_structured(session,settings,source_id,text,raw):
    # This only prepares a preview. The current authenticated owner's exact
    # confirmation, not a phrase prefix or a model tool call, authorizes writes.
    if not change_requested(text) and re.match(r'^(?:what|why|when|where|which|how|show|tell|find|search|read|summarize|recall|remember)\b',text.strip(),re.I):
        return None  # A read request cannot inherit instructions from its results.
    try:
        p=ActionProposal.model_validate(raw)
        if p.operation=='commitment_complete':
            if not settings.telegram_operation_state_enabled:
                return 'The conversational completion tool is not enabled. Nothing changed; you can use the dashboard’s Mark done control.'
            from ..schemas import TurnAction
            from .commitment_dialogue import handle
            action=TurnAction(operation=p.operation,source_span=text,target=p.target_id or p.title,
                actual_start=p.actual_start,actual_end=p.actual_end)
            return handle(session,settings,{},text,source_id,settings.operational_timezone,actions=[action])
        if p.operation in {'commitment_remove','commitment_restore'}:
            row=session.scalar(select(Commitment).join(Event,Event.event_id==Commitment.event_id).where(
                Event.user_id==settings.user_id,Commitment.commitment_id==p.target_id))
            if not row or bool(row.archived_at)!=(p.operation=='commitment_restore'):
                return 'Which commitment do you mean? Nothing changed.'
            from .permissions import authorize_action
            params={'commitment_id':row.commitment_id,'revision':row.revision}
            authorize_action(session,settings,p.operation,params)
            description=('Remove commitment: '+row.title+'\nHide this item and stop its reminders. Any linked Ahsan OS Calendar event will be cancelled. '
                'This is recoverable, not completion; existing evidence and XP stay unchanged.' if p.operation=='commitment_remove' else
                'Restore commitment: '+row.title+'\nNo new XP; cancelled Calendar entries are not automatically recreated.')
            return store_preview(session,settings,source_id,p.operation,params,description)
        if p.operation=='canonical_correction':
            from ..operational_time import ensure_aware
            event=session.scalar(select(Event).where(Event.user_id==settings.user_id,Event.event_id==p.target_id,
                Event.privacy_class!='local_only'))
            if not event or not p.metric or p.value is None:raise ValueError()
            params={'target_record_id':event.event_id,'field':p.metric,'new_value':p.value,
                'revision':int(event.payload.get('revision',1)),'effective_at':ensure_aware(event.occurred_at_utc).isoformat()}
            description='Correction preview: '+p.metric+' → '+str(p.value)+' for record '+event.event_id+' ('+event.operational_date.isoformat()+'). Original evidence and published reports stay unchanged; generated Sheets rows update through projection.'
        elif p.operation=='workspace_document_append':
            from .workspace import read_resource
            current=read_resource(session,settings,p.target_id)
            if not current.get('revision') or not p.content:return 'Which registered document and exact text should I append?'
            params={'resource_id':p.target_id,'revision':current['revision'],'content':p.content}
            description='Append preview: '+current['resource']['title']+'\nExact text:\n'+p.content
        else:
            params={'title':p.title or '', 'pillar':p.pillar or 'personal','start':p.start,'end':p.end}
            if p.operation!='commitment_create':
                row=session.scalar(select(Commitment).join(Event,Event.event_id==Commitment.event_id).where(
                    Event.user_id==settings.user_id,Commitment.commitment_id==p.target_id))
                if not row or row.archived_at or row.status not in {'proposed','confirmed','in_progress'}:return 'Which current commitment should I change?'
                params.update(commitment_id=row.commitment_id,revision=row.revision,title=row.title,pillar=row.pillar)
            if p.operation!='commitment_cancel':
                if not params['title']:return 'What title should I use?'
                if bool(p.start)!=bool(p.end) or (p.operation!='commitment_create' and not p.start):
                    return 'What date, start and end time should I use?'
                if p.start:
                    start,end=datetime.fromisoformat(p.start),datetime.fromisoformat(p.end)
                    if not start.tzinfo or not end.tzinfo or end<=start or (end-start).total_seconds()>86400:raise ValueError()
            description=('Cancel preview: ' if p.operation=='commitment_cancel' else 'Schedule preview: ')+params['title']
            if p.start:description+='\n'+p.start+' → '+p.end
            elif p.operation=='commitment_create':description+='\nUnscheduled commitment; no Calendar event will be created.'
        return store_preview(session,settings,source_id,p.operation,params,description)
    except Exception:
        return 'I could not validate that workspace change. Nothing was changed; please specify the target and exact change.'


def registration_request(session,settings,text,source_id):
    match=re.fullmatch(r'register ahsan os (document|sheet)\s+([A-Za-z0-9_-]{10,150})',text.strip(),re.I)
    if not match:return None
    from .workspace import _metadata
    try:
        meta=_metadata(session,settings,match[2])
        kind=match[1].lower()
        expected='application/vnd.google-apps.'+('document' if kind=='document' else 'spreadsheet')
        if meta.get('mimeType')!=expected:raise ValueError()
        return store_preview(session,settings,source_id,'workspace_register',{'resource_id':match[2],
            'kind':kind,'title':meta['name']},'Workspace registration preview: '+meta['name']+' ('+match[2]+').\n'
            'Allow owner Telegram reads'+(' and separately confirmed append-only document edits.' if kind=='document' else '; generated Sheets edits still require canonical corrections.'))
    except Exception:
        return 'That resource is unavailable or excluded. No workspace access was added.'
