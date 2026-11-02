"""Encrypted source-linked turn outcomes, not model-written authoritative memory."""
import base64
import hashlib
import json
from datetime import timedelta
from sqlalchemy import select
from ..models import CoachAction, ProjectionOutbox, utc_now
from .conversation_history import encrypt_history, decrypt_history


def _key(source_id):
    return 'dialogue:'+hashlib.sha256(source_id.encode()).hexdigest()


def record_result(session,settings,source_id,result,*,message=None):
    from .conversation_contract import CONTRACT_VERSION, current_budget
    from ..privacy import deterministic_privacy
    if not settings.telegram_dialogue_context_enabled:return
    if deterministic_privacy((message or {}).get('text') or (message or {}).get('caption') or '').value=='local_only':return
    from .owner_lock import lock_owner
    lock_owner(session,settings.user_id)
    # Derive state from stored actions/outboxes rather than the assistant's prose.
    actions=list(session.scalars(select(CoachAction).where(CoachAction.user_id==settings.user_id,
        CoachAction.idempotency_key==source_id,
        CoachAction.action_type.in_(['telegram_change','obsidian_write'])).limit(8)))
    jobs=list(session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,
        ProjectionOutbox.dedupe_key==f'telegram:{settings.user_id}:{source_id}:reply').limit(1)))
    if jobs and settings.telegram_operation_state_enabled:
        from .commitment_dialogue import bind_delivery
        bind_delivery(session,settings,source_id,jobs[0])
    body={'version':CONTRACT_VERSION,'source_id':source_id,
        'reply_to_message_id':((message or {}).get('reply_to_message') or {}).get('message_id'),
        'recorded_at':utc_now().isoformat(),
        'actions':[{'id':a.action_id,'type':a.action_type,'status':a.status} for a in actions],
        'delivery_job_ids':[j.job_id for j in jobs],
        'event_id':result.get('event_id'),
        'needs_clarification':bool(result.get('checkin_date_required') or result.get('clarification_required'))}
    from .commitment_dialogue import outcomes
    operation=outcomes(session,settings,source_id)
    if operation:
        body['operation_outcome']=operation
        if operation.get('preview_id') and not any(a.action_id==operation['preview_id'] for a in actions):
            preview=session.get(CoachAction,operation['preview_id'])
            if preview and preview.user_id==settings.user_id:
                body['actions'].append({'id':preview.action_id,'type':preview.action_type,'status':preview.status})
                actions.append(preview)
    from .turns import record_outcomes
    record_outcomes(session,settings,source_id,actions=actions,delivery_ids=body['delivery_job_ids'])
    budget=current_budget()
    if budget:body['usage_bounds']={'model_rounds':budget.model_rounds,'tool_calls':budget.tool_calls}
    if settings.conversation_diagnostics_enabled:
        from .conversation_diagnostics import record_trace
        record_trace(session,settings,source_id,body)
    row=session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,
        CoachAction.idempotency_key==_key(source_id)))
    payload={'ciphertext':base64.b64encode(encrypt_history(json.dumps(body).encode(),settings)).decode(),
             'version':CONTRACT_VERSION}
    if row:row.proposal=payload
    else:session.add(CoachAction(user_id=settings.user_id,action_type='telegram_dialogue',
        status='retained',idempotency_key=_key(source_id),proposal=payload))
    session.flush()


def context(session,settings,*,private_authorized=False):
    from .permissions import policy
    if not settings.telegram_dialogue_context_enabled or not private_authorized or not policy(session,settings).read_records:return []
    rows=session.scalars(select(CoachAction).where(CoachAction.user_id==settings.user_id,
        CoachAction.action_type=='telegram_dialogue',CoachAction.created_at>=utc_now()-timedelta(hours=72))
        .order_by(CoachAction.created_at.desc()).limit(4))
    result=[]
    for row in rows:
        try:body=json.loads(decrypt_history(base64.b64decode(row.proposal['ciphertext']),settings))
        except (ValueError,KeyError,UnicodeError):continue
        for action in body['actions']:
            current=session.get(CoachAction,action['id'])
            action['status']=current.status if current and current.user_id==settings.user_id else 'unavailable'
            if current and current.user_id==settings.user_id and current.action_type=='telegram_change':
                from .telegram_actions import action_data
                try:action['pending_preview']=action_data(current,settings) if current.status in {'draft','proposed'} else None
                except (ValueError,KeyError):action['pending_preview']=None
        # These remain pointers into authoritative state, not cached delivery claims.
        body['deliveries']=[{'id':j.job_id,'status':j.status,'target':j.target}
            for identity in body.get('delivery_job_ids',[]) if (j:=session.get(ProjectionOutbox,identity))
            and j.user_id==settings.user_id]
        body['basis']='application_receipts_not_proof_of_device_download'
        result.append(body)
    result=list(reversed(result))
    if settings.telegram_operation_state_enabled:
        from .commitment_dialogue import selection_context
        selected=selection_context(session,settings)
        if selected:result.append({'application_selection_state':selected,'basis':'owned_record_ids_not_model_memory'})
    return result
