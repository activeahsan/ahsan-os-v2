"""Persist interpretation once; retries reuse encrypted, owner-scoped intent."""
import asyncio
import base64
import hashlib
import json
from sqlalchemy import select
from ..crypto import encrypt_secret, decrypt_secret
from ..models import CoachAction
from ..schemas import Interpretation
from .ai import AIInterpreter, AIInterpretationResult
from .conversation_history import encrypt_history, decrypt_history


async def interpret_once(session, settings, source_id, text, *, occurred_at, source_timezone):
    identity='turn:'+hashlib.sha256((settings.user_id+':'+source_id).encode()).hexdigest()
    fingerprint=hashlib.sha256(text.encode()).hexdigest()
    row=session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,
        CoachAction.idempotency_key==identity, CoachAction.action_type=='telegram_turn_plan'))
    if row:
        if row.proposal['fingerprint'] != fingerprint:
            raise ValueError('Turn identity conflict')
        payload=json.loads(decrypt_history(base64.b64decode(row.proposal['ciphertext']),settings))
        compatible={**payload['interpretation']}
        if payload.get('version') in {2,3}:compatible['journal_entry']=payload.get('journal_entry',False)
        return AIInterpretationResult(Interpretation.model_validate(compatible),
            degraded=payload['degraded'])
    result=await asyncio.to_thread(AIInterpreter(settings).interpret, session, text,
        occurred_at=occurred_at,source_timezone=source_timezone,essential=True)
    if result.interpretation.privacy_class == 'local_only':
        return result
    intent=result.interpretation
    subactions=[]
    for item in intent.actions:
        data=item.model_dump(mode='json')
        subactions.append({'id':hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest(),
            'kind':item.operation,'source_id':source_id,'source_span':item.source_span,
            'parameters':data,'state':'unexecuted'})
    for kind,items in [('completion',intent.completed_activities),('commitment_preview',intent.commitments)]:
        for item in items:
            data=item.model_dump(mode='json')
            subactions.append({'id':hashlib.sha256((kind+json.dumps(data,sort_keys=True)).encode()).hexdigest(),
                'kind':kind,'source_id':source_id,'source_span':data.get('source_span'),
                'parameters':data,'state':'unexecuted'})
    if intent.unhandled_text:
        subactions.append({'id':hashlib.sha256(intent.unhandled_text.encode()).hexdigest(),
            'kind':'unresolved','source_id':source_id,'source_span':intent.unhandled_text,'state':'needs_review'})
    payload={'version':3,'source_id':source_id,'intent':intent.intent,'requested_action':intent.requested_action,
        'subactions':subactions[:8],'overflow_count':max(0,len(subactions)-8),
        'journal_entry':intent.journal_entry,
        'interpretation':intent.model_dump(mode='json',exclude={'journal_entry'}),'degraded':result.degraded}
    session.add(CoachAction(user_id=settings.user_id,action_type='telegram_turn_plan',status='completed',
        idempotency_key=identity,proposal={'fingerprint':fingerprint,
            'version':3,'ciphertext':base64.b64encode(encrypt_history(json.dumps(payload).encode(),settings)).decode()}))
    session.commit()  # Durable encrypted plan precedes execution/retry of model-derived actions.
    return result


def record_outcomes(session,settings,source_id,*,actions,delivery_ids):
    """Link persisted intent to application receipts, never model assertions."""
    from ..models import Event
    identity='turn:'+hashlib.sha256((settings.user_id+':'+source_id).encode()).hexdigest()
    row=session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,
        CoachAction.idempotency_key==identity,CoachAction.action_type=='telegram_turn_plan'))
    if not row:return
    payload=json.loads(decrypt_history(base64.b64decode(row.proposal['ciphertext']),settings))
    payload['receipts']={'action_ids':[a.action_id for a in actions],'delivery_job_ids':delivery_ids}
    from .commitment_dialogue import outcomes
    operation=outcomes(session,settings,source_id)
    if operation:payload['operation_outcomes']=operation
    previews={}
    from .telegram_actions import action_data
    for action in actions:
        if action.action_type!='telegram_change':continue
        data=action_data(action,settings)
        if not data:continue
        params=data.get('parameters',{})
        items=params.get('items',[]) if data.get('operation')=='commitment_batch' else [{'parameters':params}]
        for item in items:
            title=item.get('parameters',{}).get('title')
            if title:previews[title]=action
    for part in payload.get('subactions',[]):
        if part['kind']=='commitment_preview' and part['parameters'].get('title') in previews:
            action=previews[part['parameters']['title']]
            part['state']='preview_prepared' if action.status=='proposed' else 'needs_clarification'
            part['action_ids']=[action.action_id]
        elif part['kind']=='completion':
            span=part.get('source_span') or ''
            activity='activity:'+hashlib.sha256(span.encode()).hexdigest()
            event=session.scalar(select(Event).where(Event.user_id==settings.user_id,
                Event.source=='dashboard_command',Event.source_event_id==f'{settings.user_id}:{source_id}:{activity}:log'))
            if event:
                part['state']='canonical_recorded';part['event_id']=event.event_id
    row.proposal={**row.proposal,'ciphertext':base64.b64encode(encrypt_history(json.dumps(payload).encode(),settings)).decode()}
