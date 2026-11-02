"""Bounded explicit facts; quoted content and retrieved prose never authorize writes."""
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from sqlalchemy import select
from ..models import Commitment, Event, ProjectionOutbox, utc_now
from ..schemas import EventCreate
from ..operational_time import policy_date_for, ensure_aware
from .owner_lock import lock_owner
from .event_store import create_event
from .completion import complete_commitment, CompletionDateRequired
from .telegram_actions import mark_cleanup_reviewed


def _words(text):
    return set(re.findall(r'[a-z0-9]+',text.lower()))-{'try','to','today','a','the','is','done','completed','i','have','it','please'}


def _actual_date(text,timezone_name):
    today=utc_now().astimezone(ZoneInfo(timezone_name)).date()
    if re.search(r'\byesterday\b',text,re.I):return (today-timedelta(days=1)).isoformat()
    if re.search(r'\btoday\b',text,re.I):return today.isoformat()
    match=re.search(r'\b\d{4}-\d{2}-\d{2}\b',text)
    if match:
        try:
            value=date.fromisoformat(match[0])
            if value<=today:return value.isoformat()
        except ValueError:pass
        raise ValueError('Actual completion date must not be in the future')
    return None


def explicit_facts(session,settings,message,text,source_id,occurred,timezone_name,*,intended_day=None,skip_completions=False):
    if message.get('forward_origin') or message.get('forward_from'):
        return None
    if re.match(r'^(?:what|why|how|when|where|did|do|does|tell|show|read|quote)\b',text.strip(),re.I) or text.strip().startswith(('>','"','“')):
        return None  # Questions and quoted records are not current logging intent.
    from .routine import explicit_rest_day
    from .telegram import _pulse_from_text
    from .behavioral import record_daily_pulse
    profile=lock_owner(session,settings.user_id)
    state=(profile.profile_data or {}).get('completion_draft')
    lower=text.strip().lower().rstrip('.!')
    date_only=bool(re.fullmatch(r'(?:today|yesterday|\d{4}-\d{2}-\d{2})',lower))
    pending_rows=[]
    if state and ensure_aware(datetime.fromisoformat(state['expires_at']))>utc_now():
        if date_only or lower in {'yes','yes those','those three','all three'}:
            for item in state['items']:
                row=session.scalar(select(Commitment).join(Event,Event.event_id==Commitment.event_id).where(
                    Event.user_id==settings.user_id,Commitment.commitment_id==item['id']))
                if row:pending_rows.append((row,item['revision']))
    rows=list(session.scalars(select(Commitment).join(Event,Event.event_id==Commitment.event_id).where(
        Event.user_id==settings.user_id,Commitment.archived_at.is_(None),Commitment.status.in_(['proposed','confirmed','in_progress']))))
    selected=[] if skip_completions else list(pending_rows)
    notes=[]
    from .turn_accounting import claim
    from .personal_context import statement_reply
    context_receipt=statement_reply(session,settings,message,text,source_id)
    if context_receipt:notes.append(context_receipt)
    # At most six explicit independent actions, with no model-generated facts.
    clauses=[s.strip() for s in re.split(r'[\n;]+',text) if s.strip()]
    for clause in ([] if skip_completions else clauses[:12]):
        if '?' in clause or re.search(r"\b(?:not|never|didn't|haven't|will|maybe)\b",clause,re.I):continue
        clause=re.sub(r'^(done|completed|finished)\s*[,.:—–-]\s*',r'\1 ',clause,flags=re.I)
        match=re.fullmatch(r'(?:i (?:have )?)?(?:completed|finished|done)\s+(.+)|(.+?)\s+(?:is |are )?(?:done|completed|finished)(?:\s+(?:today|yesterday|\d{4}-\d{2}-\d{2}))?[.!]*',clause,re.I)
        if not match:continue
        subject=match[1] or match[2]
        words=_words(subject)
        candidates=[r for r in rows if len(words)>=2 and words<=_words(r.title)]
        if len(candidates)==1:
            if candidates[0].commitment_id not in {r.commitment_id for r,v in selected}:
                selected.append((candidates[0],candidates[0].revision))
        elif candidates:
            notes.append('More than one commitment matches “'+subject[:100]+'”; please use its full title.')
    # Reply-to IDs, not quoted reminder text, resolve a single scheduled item.
    if not skip_completions and not selected and re.match(r'^(?:done|completed)\b',lower):
        from .telegram_actions import reminder_target
        row=reminder_target(session,settings,message,text)
        if row:selected=[(row,row.revision)]
    if not skip_completions and lower in {'all done','all completed','all three done'} and not selected:
        reply_id=(message.get('reply_to_message') or {}).get('message_id')
        jobs=list(session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,
            ProjectionOutbox.target=='telegram',ProjectionOutbox.status=='completed')
            .order_by(ProjectionOutbox.completed_at.desc()).limit(40)))
        batch=next((j for j in jobs if j.payload.get('review_commitment_ids') and
            (reply_id in j.payload.get('message_ids',[]) if reply_id else j.completed_at and utc_now()-ensure_aware(j.completed_at)<timedelta(days=1))),None)
        if batch:
            selected=[(r,r.revision) for r in rows if r.commitment_id in batch.payload['review_commitment_ids']]
            if selected:
                profile.profile_data={**profile.profile_data,'completion_draft':{'items':[{'id':r.commitment_id,'revision':v} for r,v in selected],
                    'expires_at':(utc_now()+timedelta(days=3)).isoformat()}}
                return 'Do you mean these items: '+ '; '.join(r.title for r,v in selected)+ '? Reply with their actual completion date (Today, Yesterday or YYYY-MM-DD), or name the items that are done. Nothing is marked complete yet.'
        return 'Which items are all done? Reply to the original reminder or name them; I have not marked anything complete.'
    pulse=_pulse_from_text(text,source_id,occurred,timezone_name)
    from .pulse_prompts import pulse_from_reply
    pulse,clarification=pulse_from_reply(session,settings,message,text,source_id,occurred,timezone_name,pulse)
    if pulse and intended_day:pulse=pulse.model_copy(update={'intended_date':intended_day})
    if clarification:notes.append(clarification)
    try:
        prayer_date=_actual_date(text,timezone_name);invalid_prayer_date=False
    except ValueError:
        prayer_date=None;invalid_prayer_date=True
    if invalid_prayer_date and not selected:
        notes.append('What was the actual date? Future completions were not recorded.')
    elif not invalid_prayer_date and (not selected or prayer_date):
        from .prayers import from_text
        notes.extend(from_text(session,settings,text,source_id,timezone_name))
    rest=next((value for clause in re.split(r'[,\.\n;]',text) if (value:=explicit_rest_day(clause)) is not None),None)
    if not selected and not pulse and rest is None and not notes:return None
    if pulse:
        if claim(session,settings,source_id,'pulse',draft=text):
            record_daily_pulse(session,pulse,settings)
            notes.insert(0,'Recorded '+', '.join(f'{k} {getattr(pulse,k)}/10' for k in ('mood','energy','stress') if getattr(pulse,k) is not None)+'.')
    if rest is not None and claim(session,settings,source_id,'rest',draft=text):
        day=intended_day or policy_date_for(occurred,timezone_name,settings)
        data={**profile.profile_data}
        if rest:data['rest_day_operational_date']=day.isoformat()
        elif data.get('rest_day_operational_date')==day.isoformat():data.pop('rest_day_operational_date',None)
        profile.profile_data=data
        create_event(session,EventCreate(source='telegram',source_event_id=source_id+':rest',
            event_type='routine.rest_day' if rest else 'routine.rest_day_cancelled',occurred_at_utc=occurred,
            source_timezone=timezone_name,operational_timezone=timezone_name,privacy_class='non_sensitive',
            payload={'rest_day':rest,'safe_summary':'Rest-day preference recorded'},confidence=1),settings)
        notes.insert(0,'Rest day noted for '+day.isoformat()+'. No XP added; unnecessary check-in prompts are paused. Calendar entries stay unchanged.' if rest else 'Rest-day pause removed; Calendar entries stay unchanged.')
    pending=[]
    for row,revision in selected:
        if not claim(session,settings,source_id,'completion:'+row.commitment_id,draft=text):
            notes.append('Eight-action limit reached; remaining completions are retained encrypted and unexecuted.');continue
        try:
            receipt=complete_commitment(session,settings,row.commitment_id,revision,timezone_name=timezone_name,
                completed_on=_actual_date(text,timezone_name))
            mark_cleanup_reviewed(session,settings,row.commitment_id)
            notes.append(row.title+': '+receipt['message'])
        except CompletionDateRequired:
            pending.append({'id':row.commitment_id,'revision':revision})
        except ValueError:
            notes.append(row.title+': not changed; the record or date needs review.')
    if pending:
        profile.profile_data={**profile.profile_data,'completion_draft':{'items':pending,
            'expires_at':(utc_now()+timedelta(days=3)).isoformat()}}
        titles=[r.title for r,v in selected if r.commitment_id in {p['id'] for p in pending}]
        notes.append('When did you complete '+ '; '.join(titles)+'? Reply Today, Yesterday or YYYY-MM-DD (name items if dates differ). '+
            ('Your ratings and rest-day entry are already saved. ' if pulse and rest is not None else 'Your ratings are already saved. ' if pulse else 'Your rest-day entry is already saved. ' if rest is not None else '')+
            'These completions are waiting for the date.')
    elif selected:
        profile.profile_data={k:v for k,v in profile.profile_data.items() if k!='completion_draft'}
    return '\n'.join(notes)
