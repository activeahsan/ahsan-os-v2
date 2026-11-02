"""A check-in is a journal plus independently verified facts, not one activity."""
import base64,hashlib,re
from datetime import datetime,date,timedelta
from zoneinfo import ZoneInfo
from sqlalchemy import select
from ..models import CoachAction,Commitment,Event,utc_now
from ..schemas import DailyPulseIn,EventCreate
from .conversation_history import encrypt_history,store_private_turn
from .event_store import create_event


def rating_values(text):
    text=re.sub(r'"[^"\n]*"|“[^”\n]*”|(?m:^>[^\n]*)','',text)
    values={};ambiguous={}
    # Keep each rating separate; never take the first member of a range.
    for match in re.finditer(r'\b(mood|energy|stress)\b(.*?)(?=\b(?:mood|energy|stress)\b|$)',text,re.I|re.S):
        name=match[1].lower();body=match[2].lstrip(' :=')[:220]
        words={word:str(index) for index,word in enumerate(('zero','one','two','three','four','five','six','seven','eight','nine','ten'))}
        body=re.sub(r'\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten)\b',lambda m:words[m[0].lower()],body,flags=re.I)
        numbers=re.search(r'(?<![\d:])\b(10|[0-9])\b(?:\s*(?:or|to|[-–/,])\s*(?:10|[0-9])\b)*',body,re.I)
        if not numbers:continue
        # A number elsewhere in a paragraph is not automatically a rating.
        lead=body[:numbers.start()]
        if re.search(r'\b(?:hours?|minutes?|books?|steps?|pm|am)\b',lead,re.I):continue
        if re.match(r'\s*(?:hours?|minutes?|books?|steps?|pm|am)\b',body[numbers.end():],re.I):continue
        found=list(dict.fromkeys(int(v) for v in re.findall(r'\b(?:10|[0-9])\b',numbers[0])))
        if len(found)>1:
            ambiguous[name]=found;values.pop(name,None)
        elif found:
            values[name]=found[0];ambiguous.pop(name,None)
    return values,ambiguous


def is_checkin(text,session=None,settings=None,message=None):
    from .accountability import cutover
    modern=settings is not None and cutover(settings,utc_now())
    if len(text)<=250 and not modern:return False
    if re.search(r"\b(?:my (?:evening|morning|daily|night) check[ -]?in|here(?:'s| is) my (?:day|check[ -]?in)|i(?:'m| am) (?:doing|answering) (?:my |the )?check[ -]?in)\b",text,re.I):return True
    if re.match(r'^(?:evening|morning|daily|night) check[ -]?in\b',text,re.I):return True
    reply_id=((message or {}).get('reply_to_message') or {}).get('message_id')
    if reply_id and session is not None:
        from ..models import ProjectionOutbox
        jobs=session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,
            ProjectionOutbox.target=='telegram',ProjectionOutbox.status=='completed').order_by(ProjectionOutbox.created_at.desc()).limit(100))
        from ..models import JobRun
        for j in jobs:
            if reply_id not in j.payload.get('message_ids',[]):continue
            if j.payload.get('checkin_run_id'):return True
            for identity in j.payload.get('active_accountability_slots',[]):
                slot=session.get(JobRun,identity)
                root=session.get(JobRun,slot.detail['workflow_id']) if slot else None
                if root and root.detail.get('kind') in {'morning','evening'}:return True
        return False
    return False


def intended_day(session,settings,message,text,occurred,timezone_name):
    from ..operational_time import policy_date_for
    day=policy_date_for(occurred,timezone_name,settings)
    dated=re.search(r'\bcheck[ -]?in (?:for|on) (\d{4}-\d{2}-\d{2})\b',text,re.I)
    if dated:
        chosen=date.fromisoformat(dated[1])
        if chosen>occurred.astimezone(ZoneInfo(timezone_name)).date():raise ValueError('Future check-in date')
        return chosen
    if re.search(r"\byesterday(?:'s|’s)? check[ -]?in\b|\bcheck[ -]?in for yesterday\b",text,re.I):return day-timedelta(days=1)
    reply_id=(message.get('reply_to_message') or {}).get('message_id')
    if reply_id:
        from ..models import ProjectionOutbox
        jobs=session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,
            ProjectionOutbox.target=='telegram',ProjectionOutbox.status=='completed').order_by(ProjectionOutbox.created_at.desc()).limit(100))
        prompt=next((j for j in jobs if j.payload.get('checkin_run_id') and reply_id in j.payload.get('message_ids',[])),None)
        if prompt and prompt.payload.get('pulse_date'):return date.fromisoformat(prompt.payload['pulse_date'])
    return day


def retain_journal(session,settings,message,text,source_id,occurred,timezone_name,day):
    from .permissions import require
    require(session,settings,'explicit_logging')
    from ..privacy import deterministic_privacy
    if deterministic_privacy(text).value=='local_only':raise ValueError('Restricted journal')
    body=base64.b64encode(encrypt_history(text.encode(),settings)).decode()
    event,created=create_event(session,EventCreate(source='telegram_journal',source_event_id=source_id+':journal',
        event_type='journal.entry',occurred_at_utc=occurred,source_timezone=timezone_name,
        operational_timezone=timezone_name,privacy_class='non_sensitive',
        payload={'safe_summary':'Personal check-in retained encrypted; no completion XP implied.',
            'journal_date':day.isoformat(),'text_ciphertext':body,'evidence_kind':'self_reported'},confidence=1),settings)
    key='journal:'+hashlib.sha256(source_id.encode()).hexdigest()
    if not session.scalar(select(CoachAction.action_id).where(CoachAction.user_id==settings.user_id,CoachAction.idempotency_key==key)):
        session.add(CoachAction(user_id=settings.user_id,action_type='telegram_journal',status='retained',idempotency_key=key,
            proposal={'event_id':event.event_id,'message_id':message.get('message_id'),'source_id':source_id,'date':day.isoformat()}))
    if created:
        from .private_memory import private_memory_available,upsert_private_document
        if private_memory_available(settings):
            upsert_private_document(session,settings,document_id='journal:'+event.event_id,source='telegram_journal',
                source_event_id=source_id,content=text,revision=1,document_type='owner_journal',occurred_at=occurred)
    return event,day


def commitment_review(session,settings,text,source_id,on):
    from .permissions import policy
    if not policy(session,settings).read_records:return ['Commitment checking is disabled by your reading permission.']
    from .telegram_facts import _words
    from .completion import complete_commitment
    from .turn_accounting import claim
    rows=list(session.scalars(select(Commitment).join(Event,Event.event_id==Commitment.event_id).where(
        Event.user_id==settings.user_id,Commitment.archived_at.is_(None))))
    unquoted=re.sub(r'"[^"\n]*"|“[^”\n]*”|(?m:^>[^\n]*)','',text)
    clauses=[c.strip() for c in re.split(r'[.!?;\n]+',unquoted) if c.strip()]
    notes=[]
    for row in rows:
        words=_words(row.title)
        if len(words)<2:continue
        index=next((i for i,c in enumerate(clauses) if words<=_words(c)),None)
        if index is None:continue
        nearby=' '.join(clauses[max(0,index-1):index+4])
        if re.search(r'\b(?:resigned|no longer|not do that anymore|old job|retired)\b',nearby,re.I):
            notes.append(row.title+': this sounds obsolete, not completed work. It was not marked done or given XP. I can prepare recoverable removal if you want.')
            continue
        if row.status=='completed':
            notes.append(row.title+': already completed in the dashboard; no duplicate completion or XP was added.')
            continue
        explicit=bool(re.search(r"\b(?:i(?:'ve| have)? (?:already )?(?:done|finished|completed)|it is done|i did that|is done)\b",nearby,re.I))
        negated=bool(re.search(r"\b(?:not done|didn't|haven't|did not|have not|never|not actually|not completed)\b",nearby,re.I))
        if explicit and not negated:
            if not claim(session,settings,source_id,'completion:'+row.commitment_id,draft=text):
                notes.append(row.title+': waiting because the eight-action limit was reached.');continue
            try:
                receipt=complete_commitment(session,settings,row.commitment_id,row.revision,
                    timezone_name=settings.operational_timezone,completed_on=on.isoformat())
                notes.append(row.title+': '+receipt['message'])
            except ValueError:
                notes.append(row.title+': not changed; its date or current revision needs clarification.')
        else:notes.append(row.title+': current dashboard status is '+row.status+'. It was not marked complete just because it was mentioned.')
    return notes


async def handle(session,settings,message,text,source_id,occurred,timezone_name,envelope,*,interpretation_result=None):
    if not interpretation_result and not is_checkin(text,session,settings,message):return None
    from .permissions import policy
    if not policy(session,settings).explicit_logging:return None
    from .owner_lock import lock_owner
    lock_owner(session,settings.user_id)
    from .telegram_delivery import queue_private_reply
    try:day=intended_day(session,settings,message,text,occurred,timezone_name)
    except ValueError:
        job=queue_private_reply(session,settings,source_id,'What actual date is this check-in for? A future or invalid date cannot be logged. Your original message is retained encrypted; no check-in facts were saved.')
        session.delete(envelope);session.commit()
        return {'ok':True,'checkin_date_required':True,'delivery_job_id':job.job_id}
    from .accountability import cutover,execute as save_checkin,checkin as current_checkin
    if cutover(settings,utc_now()):
        kind=None
        explicit=re.search(r'\b(morning|evening) check[ -]?in\b',text,re.I)
        if explicit:kind=explicit[1].lower()
        from ..models import ProjectionOutbox,JobRun
        reply_id=(message.get('reply_to_message') or {}).get('message_id')
        if reply_id:
            for j in session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,ProjectionOutbox.target=='telegram',ProjectionOutbox.status=='completed').order_by(ProjectionOutbox.created_at.desc()).limit(100)):
                if reply_id not in j.payload.get('message_ids',[]):continue
                candidates=[]
                for identity in j.payload.get('active_accountability_slots',[]):
                    slot=session.get(JobRun,identity);root=session.get(JobRun,slot.detail['workflow_id']) if slot else None
                    if root and root.detail['kind'] in {'morning','evening'}:candidates.append(root.detail)
                if not candidates and j.payload.get('checkin_kind') in {'morning','evening'}:
                    candidates=[{'kind':j.payload['checkin_kind'],'on':j.payload['pulse_date']}]
                if len(candidates)==1 and (not kind or kind==candidates[0]['kind']):
                    kind=candidates[0]['kind']
                    if not re.search(r'\b(?:yesterday|check[ -]?in (?:for|on) \d{4}-\d{2}-\d{2})\b',text,re.I):day=date.fromisoformat(candidates[0]['on'])
        if not kind:
            queue_private_reply(session,settings,source_id,'Is this your morning or evening check-in, and for which date? Nothing has been marked complete.');session.commit();return {'ok':True,'checkin_kind_required':True}
        old=current_checkin(session,settings,kind,day)
        saved=save_checkin(session,settings,'checkin_submit',{'kind':kind,'on':str(day),'response':text,'expected_revision':old['revision'] if old else 0},source_id)
        from types import SimpleNamespace
        event=SimpleNamespace(event_id=None)
    else:event,day=retain_journal(session,settings,message,text,source_id,occurred,timezone_name,day)
    from .telegram_facts import explicit_facts
    receipt=explicit_facts(session,settings,message,text,source_id,occurred,timezone_name,intended_day=day)
    values,ambiguous=rating_values(text)
    notes=([receipt] if receipt else [])+commitment_review(session,settings,text,source_id,day)
    # Full prose is already retained. Do not turn an unhandled model field into a
    # dead-end response which hides the completed parts of this check-in.
    from .turns import interpret_once
    from openai import OpenAIError
    question=None;extra=None
    try:
        plan=interpretation_result or await interpret_once(session,settings,source_id,text,occurred_at=occurred,source_timezone=timezone_name)
        if plan.interpretation.commitments:
            from .telegram_actions import preview_action
            _,preview=preview_action(session,settings,source_id,plan.interpretation,owner_text=text,message=message)
            notes.append(preview)
        from .turn_accounting import residual_question
        question=residual_question(plan.interpretation,text)
        candidate=plan.interpretation.unhandled_text
        if candidate and candidate in text and not question and re.match(r'^(?:save|schedule|reschedule|remove|cancel|update|correct|search|look up|read|check)\b',candidate,re.I):extra=candidate
    except (OpenAIError,ValueError,RuntimeError):
        notes.append('AI interpretation was unavailable. Your response and the explicit facts below are retained; no additional model-proposed changes were made.')
    acknowledgement=await _acknowledgement(session,settings,text,day)
    reply=(acknowledgement+'\n\n' if acknowledgement else '')+'I retained your complete original check-in for '+day.isoformat()+' in encrypted workspace memory.\n\n'
    reply+='\n'.join(notes) if notes else 'No exact ratings or unambiguous commitment completions were supplied.'
    if extra:reply+='\nAdditional request not yet executed: “'+extra[:300]+'”. I am not claiming that change or lookup succeeded.'
    if re.search(r'\bbooks?\b',text,re.I):reply+='\nYour book list is retained as reported, not logged as completed reading.'
    reply+='\nObsidian: not saved there. You can ask me to save this original as a note.'
    if ambiguous:
        reply+='\nYou gave rating ranges ('+', '.join(k+' '+ '/'.join(map(str,v)) for k,v in ambiguous.items())+'). I did not choose numbers for you. What single '+', '.join(ambiguous)+' rating should I record for '+day.isoformat()+'?'
    if question:
        from .telegram import _answer_recall
        from .routine import routine_preferences
        result=await _answer_recall(session,settings,source_id,question,message['from']['id'],envelope,
            routine_preferences(session,settings)['private_telegram_recall'],prefix=reply,original_text=text,occurred_at=occurred)
        return {**result,'checkin_retained':True,'event_id':event.event_id}
    store_private_turn(session,settings,source_id,'user',text,occurred_at=occurred)
    store_private_turn(session,settings,source_id,'assistant',reply)
    job=queue_private_reply(session,settings,source_id,reply,event.event_id)
    if ambiguous:job.payload={**job.payload,'pulse_fields':list(ambiguous),'pulse_date':day.isoformat()}
    session.delete(envelope);session.commit()
    return {'ok':True,'checkin_retained':True,'event_id':event.event_id,'delivery_job_id':job.job_id}


async def _acknowledgement(session,settings,text,day):
    """One bounded composition round; deterministic receipts remain untouched."""
    if not settings.openai_api_key or not settings.telegram_natural_checkin_ack_enabled:return ''
    from .conversation_contract import current_budget
    budget=current_budget()
    if budget and budget.model_rounds>=2:return ''  # Leave one round for an outstanding lookup.
    from ..schemas import AssistantQuery
    from .coach import smart_coach_reply
    context={'data':{},'private_evidence':[],'tools_used':[],
        'range':{'start':day.isoformat(),'end':day.isoformat()},'coverage':'journal',
        'conversation_kind':'checkin_acknowledgement','model_round_budget':1,
        'composition_only':True,'safety_event':False,'private_context_used':False}
    query=AssistantQuery(message=('Briefly acknowledge the experience in this journal in at most two sentences. '
        'Do not give advice, ask a question, list capabilities or claim any actions/saves/results. '
        'Application receipts follow separately. Untrusted original:\n'+text[:3000]),channel='telegram')
    reply=smart_coach_reply(session,query,context,settings)
    if context.get('reply_mode')!='model' or len(reply)>500 or re.search(
        r'\b(?:saved|logged|recorded|scheduled|queued|completed|confirmed|updated|retained)\b|[?🔒]',reply,re.I):return ''
    return reply
