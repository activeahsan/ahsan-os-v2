"""Bounded sub-actions and encrypted unexecuted drafts; no prose in diagnostics."""
import base64,json,hashlib
from sqlalchemy import select
from ..models import CoachAction
from .conversation_history import encrypt_history
from .owner_lock import lock_owner


def claim(session,settings,source_id,action_id,*,draft=''):
    lock_owner(session,settings.user_id)
    key='account:'+hashlib.sha256(source_id.encode()).hexdigest()
    row=session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,
        CoachAction.action_type=='telegram_turn_accounting',CoachAction.idempotency_key==key))
    if not row:
        row=CoachAction(user_id=settings.user_id,action_type='telegram_turn_accounting',status='draft',
            idempotency_key=key,proposal={'actions':[],'overflow':[]});session.add(row);session.flush()
    data=row.proposal
    if action_id in data['actions']:return True
    if len(data['actions'])>=8:
        if action_id not in [x['id'] for x in data['overflow']]:
            encrypted=base64.b64encode(encrypt_history(draft.encode(),settings)).decode()
            row.proposal={**data,'overflow':[*data['overflow'],{'id':action_id,'ciphertext':encrypted}]}
        return False
    row.proposal={**data,'actions':[*data['actions'],action_id]};return True


def retain_remainder(session,settings,source_id,text):
    if not text:return ''
    key='unhandled:'+hashlib.sha256(source_id.encode()).hexdigest()
    if not session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,CoachAction.idempotency_key==key)):
        session.add(CoachAction(user_id=settings.user_id,action_type='telegram_unexecuted_draft',status='draft',idempotency_key=key,
            proposal={'ciphertext':base64.b64encode(encrypt_history(text.encode(),settings)).decode()}))
    return 'I haven’t carried out this part yet: “'+text[:240]+'”. Please tell me the target or missing detail so I can continue it; the other receipts above are separate.'


def residual_question(interpretation,original):
    import re
    value=interpretation.unhandled_text
    return value if value and value in original and re.match(r'^(?:what|why|how|when|where|which|can you tell|tell me about)\b',value,re.I) else None


def completed_parts(session,settings,source_id,text,interpretation):
    import re
    from ..models import Commitment,Event
    from .actions import execute_typed_action
    from .telegram import _activity_payload
    from .telegram_facts import _words,_actual_date
    from ..schemas import Interpretation
    notes=[]
    from ..privacy import deterministic_privacy
    if interpretation.privacy_class=='local_only' or deterministic_privacy(text).value=='local_only':return notes
    if text.strip().startswith(('>','"','“')):return notes
    rows=list(session.scalars(select(Commitment).join(Event,Event.event_id==Commitment.event_id).where(Event.user_id==settings.user_id)))
    for index,item in enumerate(interpretation.completed_activities):
        span=item.source_span
        if any(a.operation=='commitment_complete' and (span in a.source_span or a.source_span in span)
               for a in interpretation.actions):continue
        unquoted=re.sub(r'"[^"\n]*"|“[^”\n]*”|(?m:^>[^\n]*)','',text)
        if span not in unquoted or '?' in span or re.search(r'["“”>]',span):continue
        probe=Interpretation(event_type='completion.verified',privacy_class='non_sensitive',activity_status='completed',pillar=item.pillar)
        if not _activity_payload(probe,span).get('status'):continue
        if any(len(_words(span)&_words(r.title))>=2 and _words(r.title)<=_words(span) for r in rows):continue
        try:on=_actual_date(span,settings.operational_timezone)
        except ValueError:
            notes.append('Future completion was not saved; please provide the actual date.');continue
        from ..models import utc_now
        from zoneinfo import ZoneInfo
        if on and on!=utc_now().astimezone(ZoneInfo(settings.operational_timezone)).date().isoformat():
            notes.append(retain_remainder(session,settings,source_id+':activity-date:'+str(index),span));continue
        identity='activity:'+hashlib.sha256(span.encode()).hexdigest()
        if not claim(session,settings,source_id,identity,draft=span):
            notes.append('Eight-action limit reached; the remaining activity is retained encrypted and unexecuted.');continue
        try:
            result=execute_typed_action(session,settings,'log',{'pillar':item.pillar,'status':'completed',
                'summary':span,'evidence':span,'metric':item.metric,'value':item.value},source_id+':'+identity,True)
            notes.append(result['message'])
        except ValueError:
            notes.append(retain_remainder(session,settings,source_id+':activity:'+str(index),span))
    return notes
