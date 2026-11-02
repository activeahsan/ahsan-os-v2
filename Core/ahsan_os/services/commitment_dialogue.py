"""Owner-bound operation/selection state. Language never changes the operation by default.

State and receipts are encrypted; only pseudonymous trace metadata is exposed.
The canonical completion/removal services remain the sole mutation path.
"""
import base64
import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from sqlalchemy import select
from ..models import CoachAction, Commitment, Event, CalendarLink, utc_now
from ..operational_time import ensure_aware
from .conversation_history import encrypt_history, decrypt_history
from .owner_lock import lock_owner

VERSION = 1
EXISTING = {'commitment_complete','commitment_remove','commitment_restore','commitment_cancel',
            'commitment_schedule','commitment_reschedule'}


def _decode(row,settings):
    try:
        data=json.loads(decrypt_history(base64.b64decode(row.proposal['ciphertext']),settings))
        if data.get('version')!=VERSION:return None
        if data.get('owner')!=settings.user_id or data.get('chat')!=settings.telegram_allowed_user_id:return None
        return data
    except (ValueError,KeyError,TypeError,UnicodeError):return None


def _save(row,settings,data):
    row.proposal={'version':VERSION,'ciphertext':base64.b64encode(
        encrypt_history(json.dumps(data,default=lambda x:x.isoformat() if isinstance(x,datetime) else None).encode(),settings)).decode()}


def owned_rows(session,settings,*,removed=False):
    return list(session.scalars(select(Commitment).join(Event,Commitment.event_id==Event.event_id).where(
        Event.user_id==settings.user_id,
        Commitment.archived_at.is_not(None) if removed else Commitment.archived_at.is_(None))
        .order_by(Commitment.created_at,Commitment.commitment_id)))


def candidates(session,settings,subject,operation):
    rows=owned_rows(session,settings,removed=operation=='commitment_restore')
    value=re.sub(r'^(?:the|my)\s+','',subject.strip(' .!"“”\''),flags=re.I)
    value=re.sub(r'\s+commitments?$','',value,flags=re.I)
    exact=[r for r in rows if r.commitment_id==value or r.title.casefold()==value.casefold()]
    if exact:return exact
    from .telegram_facts import _words
    words=_words(value)-{'mark','as','complete','commitment','commitments','already','actually','one'}
    return [r for r in rows if words and words<=_words(r.title)]


def _current(session,settings,message=None):
    reply_id=((message or {}).get('reply_to_message') or {}).get('message_id')
    rows=list(session.scalars(select(CoachAction).where(CoachAction.user_id==settings.user_id,
        CoachAction.action_type=='telegram_selection').order_by(CoachAction.created_at.desc()).limit(32)))
    for row in rows:
        data=_decode(row,settings)
        if not data or ensure_aware(datetime.fromisoformat(data['expires_at']))<utc_now():continue
        if reply_id and reply_id not in data.get('question_message_ids',[]):continue
        if row.status=='superseded':return None,None
        return row,data
    return None,None


def _remember(session,settings,source_id,operation,rows,*,selected=None,parameters=None):
    old,data=_current(session,settings)
    state=session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,
        CoachAction.idempotency_key=='selection:'+source_id,CoachAction.action_type=='telegram_selection'))
    if old and old!=state:old.status='superseded'
    if state is None:
        state=CoachAction(user_id=settings.user_id,action_type='telegram_selection',status='awaiting',
            idempotency_key='selection:'+source_id,proposal={});session.add(state)
    state.status='awaiting'
    body={'version':VERSION,'owner':settings.user_id,'chat':settings.telegram_allowed_user_id,
        'revision':(data or {}).get('revision',0)+1,'source_id':source_id,'last_source_id':source_id,
        'operation':operation,'parameters':parameters or {},
        'candidates':[{'id':r.commitment_id,'revision':r.revision,'created_at':ensure_aware(r.created_at).isoformat()} for r in rows],
        'selected_ids':selected or [],'expires_at':(utc_now()+timedelta(hours=72)).isoformat()}
    _save(state,settings,body);session.flush()
    return state,body


def bind_delivery(session,settings,source_id,delivery):
    operation=outcomes(session,settings,source_id)
    preview=session.get(CoachAction,operation['preview_id']) if operation and operation.get('preview_id') else None
    if preview and preview.user_id==settings.user_id and preview.status=='proposed':
        previous=preview.proposal.get('preview_delivery_job_ids',[])
        if preview.proposal.get('preview_delivery_job_id'):previous=[*previous,preview.proposal['preview_delivery_job_id']]
        preview.proposal={**preview.proposal,'preview_delivery_job_id':delivery.job_id,
            'preview_delivery_job_ids':list(dict.fromkeys([*previous,delivery.job_id]))[-8:],
            'context_source_id':source_id}
    row,data=_current(session,settings)
    if row and data.get('last_source_id')==source_id:
        data['question_delivery_id']=delivery.job_id
        data['question_message_ids']=delivery.payload.get('message_ids',[])
        _save(row,settings,data)


def _selection_rows(session,settings,data):
    rows={r.commitment_id:r for r in owned_rows(session,settings)+owned_rows(session,settings,removed=True)}
    result=[]
    for item in data['candidates']:
        row=rows.get(item['id'])
        if not row or row.revision!=item['revision']:return None
        result.append(row)
    return result


def _choice(text,rows,data):
    lower=text.strip().lower().rstrip('.!')
    match=re.fullmatch(r'(?:(?:the|choose|use|select|complete|remove|delete|mark)\s+)*(first|second|third|1|2|3)(?:\s+one)?(?:\s+(?:as )?(?:complete|completed|done))?',lower)
    if match:
        n={'first':0,'second':1,'third':2,'1':0,'2':1,'3':2}[match[1]]
        return rows[n:n+1]
    if re.search(r'\b(?:older|oldest|newer|newest)\s+one\b',lower):
        return [rows[0] if re.search(r'\bolder|\boldest',lower) else rows[-1]] if rows else []
    if re.search(r'\b(?:other|remaining)\b',lower):
        other=[r for r in rows if r.commitment_id not in data.get('selected_ids',[])]
        return other if len(other)==1 else []
    if lower in {'it','remove it','delete it','mark it complete','mark it as complete','complete it','that one','this one'}:
        selected=[r for r in rows if r.commitment_id in data.get('selected_ids',[])]
        return selected if len(selected)==1 else rows if len(rows)==1 else []
    return []


def _describe(rows):
    return '\n'.join(f'{i+1}. {r.title} — created {ensure_aware(r.created_at).isoformat()}; {r.status}; ref {r.commitment_id[:8]}'
                     for i,r in enumerate(rows))


def _batch_preview(session,settings,source_id,items,rows):
    from .assistant_actions import store_preview
    labels={'commitment_complete':'Mark done','commitment_remove':'Recoverably remove',
        'commitment_cancel':'Cancel','commitment_reschedule':'Change Calendar time'}
    by_id={r.commitment_id:r for r in rows};lines=[]
    targets=[i['parameters']['commitment_id'] for i in items]
    if len(targets)!=len(set(targets)):
        return 'Two requested changes address the same record. Please separate the Calendar change from completion; I will not complete and remove the same item.'
    for item in items:
        p=item['parameters'];row=by_id[p['commitment_id']]
        line=labels[item['operation']]+': '+row.title+' (ref '+row.commitment_id[:8]+')'
        if item['operation']=='commitment_complete':
            line+=' — your self-report'
            if p.get('actual_start'):line+='; '+p['actual_start']+' → '+p['actual_end']
            elif p.get('completed_on'):line+='; '+p['completed_on']
            elif utc_now()-ensure_aware(row.scheduled_start_utc or row.created_at)>timedelta(days=1):
                state,data=_remember(session,settings,source_id,'commitment_complete',rows,
                    parameters={'batch_items':items})
                data['needs_batch_date']=True;_save(state,settings,data)
                return 'What actual completion date should I use for '+row.title+'? Today, Yesterday or YYYY-MM-DD is enough. I’ll then show the complete batch preview; nothing has changed.'
        if item['operation']=='commitment_remove':
            link=session.scalar(select(CalendarLink).where(CalendarLink.commitment_id==row.commitment_id))
            line+=' — hide from active lists and reminders; '+('cancel its linked Calendar event' if link else 'no linked Calendar event')
        if p.get('start'):line+='; '+p['start']+' → '+p['end']
        lines.append('• '+line)
    return store_preview(session,settings,source_id,'commitment_batch',{'items':items},'Change preview:\n'+'\n'.join(lines))


def record_outcome(session,settings,source_id,operation,*,results=None,preview_id=None,state_revision=None,requested=None):
    if state_revision is None:
        _,current=_current(session,settings)
        state_revision=(current or {}).get('revision')
    identity='operation-result:'+source_id
    row=session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,
        CoachAction.action_type=='telegram_operation_result',CoachAction.idempotency_key==identity))
    data={'version':VERSION,'owner':settings.user_id,'chat':settings.telegram_allowed_user_id,
        'source_id':source_id,'requested_operation':requested or operation,'resolved_operation':operation,
        'results':results or [],'preview_id':preview_id,'state_revision':state_revision}
    if row:
        old=_decode(row,settings) or {}
        data['results']=(old.get('results') or [])+[r for r in data['results'] if r not in (old.get('results') or [])]
    else:
        row=CoachAction(user_id=settings.user_id,action_type='telegram_operation_result',status='retained',
            idempotency_key=identity,proposal={});session.add(row)
    _save(row,settings,data);session.flush()
    if results:
        state,selection=_current(session,settings)
        if state:
            owned={r.commitment_id:r for r in owned_rows(session,settings)+owned_rows(session,settings,removed=True)}
            ids={r.get('commitment_id') for r in results}
            for item in selection['candidates']:
                if item['id'] in ids and item['id'] in owned:item['revision']=owned[item['id']].revision
            selection['selected_ids']=[i for i in ids if i]
            _save(state,settings,selection)


def outcomes(session,settings,source_id):
    row=session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,
        CoachAction.action_type=='telegram_operation_result',CoachAction.idempotency_key=='operation-result:'+source_id))
    return _decode(row,settings) if row else None


def selection_context(session,settings):
    row,data=_current(session,settings)
    if not row:return None
    rows=_selection_rows(session,settings,data)
    if rows is None:return {'status':'stale_choices','operation':data['operation']}
    return {'operation':data['operation'],'state_revision':data['revision'],
        'needs_date':bool(data.get('needs_date')),'selected_ids':data['selected_ids'],
        'ordered_choices':[{'id':r.commitment_id,'title':r.title,'revision':r.revision,
            'created_at':ensure_aware(r.created_at).isoformat(),'status':r.status,'removed':bool(r.archived_at)} for r in rows]}


def receipt_history(session,settings):
    """Only commitment receipts; no note bodies or arbitrary action parameters."""
    rows=session.scalars(select(CoachAction).where(CoachAction.user_id==settings.user_id,
        CoachAction.action_type=='telegram_change',CoachAction.status=='completed')
        .order_by(CoachAction.created_at.desc()).limit(20))
    owned={r.commitment_id:r for r in owned_rows(session,settings)+owned_rows(session,settings,removed=True)}
    result=[]
    for action in rows:
        stored=action.proposal.get('result') or {}
        for r in stored.get('results') or [stored]:
            target=owned.get(r.get('commitment_id'))
            if not target:continue
            result.append({'action_id':action.action_id,'at':ensure_aware(action.confirmed_at or action.created_at).isoformat(),
                'operation':r.get('type'),'target_id':target.commitment_id,'title':target.title,
                'current_status':target.status,'removed':bool(target.archived_at),'revision':target.revision,
                'event_id':r.get('event_id'),'delivery_job_id':r.get('delivery_job_id')})
    for row in session.scalars(select(CoachAction).where(CoachAction.user_id==settings.user_id,
        CoachAction.action_type=='telegram_operation_result').order_by(CoachAction.created_at.desc()).limit(12)):
        data=_decode(row,settings) or {}
        for r in data.get('results',[]):
            target=owned.get(r.get('commitment_id'))
            if target and not any(x.get('event_id')==r.get('event_id') and x['target_id']==target.commitment_id for x in result):
                result.append({'action_id':data.get('preview_id'),'at':ensure_aware(row.created_at).isoformat(),
                    'operation':r.get('type'),'target_id':target.commitment_id,'title':target.title,
                    'current_status':target.status,'removed':bool(target.archived_at),'revision':target.revision,
                    'event_id':r.get('event_id')})
    return sorted(result,key=lambda r:r['at'],reverse=True)[:20]


def _complete(session,settings,source_id,rows,text,timezone_name,parameters=None):
    from .completion import complete_commitment,CompletionDateRequired
    from .telegram_facts import _actual_date
    from .turn_accounting import claim
    notes=[];results=[];pending=[]
    for row in rows:
        if not claim(session,settings,source_id,'completion:'+row.commitment_id,draft=text):
            notes.append('The eight-action limit was reached. Please continue the remaining items in another message.');continue
        try:
            result=complete_commitment(session,settings,row.commitment_id,row.revision,
                timezone_name=timezone_name,completed_on=_actual_date(text,timezone_name),
                **{k:v for k,v in (parameters or {}).items() if k in {'actual_start','actual_end'}})
            results.append(result);notes.append(row.title+': '+result['message'])
        except CompletionDateRequired:
            pending.append(row)
        except ValueError:
            notes.append(row.title+': not changed. Its status, date or permissions need review.')
    record_outcome(session,settings,source_id,'commitment_complete',results=results)
    if pending:
        state,data=_remember(session,settings,source_id,'commitment_complete',pending,
            selected=[r.commitment_id for r in pending],parameters=parameters)
        data['needs_date']=True;_save(state,settings,data)
        notes.append('When did you complete '+ '; '.join(r.title for r in pending)+'? Today, Yesterday or YYYY-MM-DD is enough. These items are waiting for their dates.')
    return '\n'.join(notes)


def _execute_selection(session,settings,source_id,operation,rows,text,timezone_name,*,parameters=None):
    if operation=='commitment_complete':
        return _complete(session,settings,source_id,rows,text,timezone_name,parameters)
    from .assistant_actions import preview_structured
    if len(rows)!=1:return None
    if operation in {'commitment_schedule','commitment_reschedule'}:
        row=rows[0]
        start=(parameters or {}).get('start');end=(parameters or {}).get('end')
        if not start or not end:
            return 'For '+row.title+', what date, start and end time should I propose? Its existing record is unchanged.'
        return preview_structured(session,settings,source_id,text,{'operation':'commitment_reschedule',
            'target_id':row.commitment_id,'start':start,'end':end})
    return preview_structured(session,settings,source_id,text,{'operation':operation,'target_id':rows[0].commitment_id})


def completion_subject(text):
    """A narrow provider-free path; typed interpretation handles other wording."""
    value=text.strip().rstrip('.!')
    value=re.sub(r'^(?:(?:okay|ok|please|can you|could you)\s*[, ]*)+','',value,flags=re.I)
    match=re.fullmatch(r'mark\s+(.+?)\s+(?:as\s+)?(?:complete|completed|done)(?:\s+(?:today|yesterday|\d{4}-\d{2}-\d{2}))?',value,re.I)
    if match:return match[1]
    match=re.fullmatch(r'(?:i\s+(?:(?:have|actually|already)\s+)*)(?:completed|finished)\s+(.+)',value,re.I)
    if match:return match[1]
    match=re.fullmatch(r'(?:complete|finish)\s+(?:the|my)\s+(.+?)(?:\s+commitment)?',value,re.I)
    if match:return match[1]
    match=re.fullmatch(r'i\s+(?:(?:have|actually|already)\s+)*(?:took|taken)\s+(?:a\s+)?shower(?:\s+.*)?',value,re.I)
    if match:return 'shower'
    return None


def feedback(text):
    return bool(re.match(r"^(?:don['’]?t lie|do not lie|stop (?:lying|hallucinating)|(?:you(?:'re| are) )?(?:lying|hallucinating)|that(?:'s| is) (?:wrong|not what i)|not an activity)\b",text.strip(),re.I))


def _owner_span(text,span):
    start=text.find(span)
    if start<0:return False
    # A typed proposal still cannot turn a negated/uncertain report into
    # self-reported completion, including within a multi-action message.
    if re.search(r"\b(?:not|never|didn't|didn’t|haven't|haven’t|maybe)\b",span,re.I):return False
    # Quoted titles inside an owner's instruction are fine; a command wholly
    # inside a quotation is not the owner's instruction.
    for quote in re.finditer(r'"[^"\n]*"|“[^”\n]*”|‘[^’\n]*’|(?m:^>[^\n]*)',text):
        if quote.start()<=start and start+len(span)<=quote.end():return False
    return not span.strip().startswith(('>','“','"'))


def handle(session,settings,message,text,source_id,timezone_name,*,actions=None):
    """Resolve explicit operations before generic logging or creation routing."""
    if message.get('forward_origin') or message.get('forward_from') or text.strip().startswith(('>','“','"')):return None
    if not actions and re.search(r'\b(?:mood|energy|stress|rest day|plan to|i will|i want to)\b',text,re.I):
        return None  # The complete-turn planner must account for the other clauses.
    from ..privacy import deterministic_privacy
    if deterministic_privacy(text).value=='local_only':return None
    lock_owner(session,settings.user_id)
    if feedback(text):
        return 'You’re right to ask for a check. I won’t treat this feedback as an activity or assume an earlier change succeeded. I can check the specific action’s receipt.'
    state,data=_current(session,settings,message)
    # Delivery IDs become available after the worker sends the original question.
    if not state and message.get('reply_to_message'):
        state,data=_current(session,settings)
        if state and data.get('question_delivery_id'):
            from ..models import ProjectionOutbox
            job=session.get(ProjectionOutbox,data['question_delivery_id'])
            reply_id=message['reply_to_message'].get('message_id')
            if not job or job.user_id!=settings.user_id or reply_id not in job.payload.get('message_ids',[]):state,data=None,None
        else:state,data=None,None
    lower=text.strip().lower().rstrip('.!')
    if re.search(r'\b(?:remov|delet)(?:e|ed|al|ing)?\b',lower) and re.match(r'^(?:did|was|has|have|why|is|check)\b',lower):
        from .permissions import require
        try:require(session,settings,'read_records')
        except ValueError:return 'Reading action history is disabled. I cannot verify that removal.'
        receipts=[r for r in receipt_history(session,settings) if r['operation']=='commitment_removed']
        matching=[r for r in receipts if r['title'].casefold() in lower or r['target_id'] in text]
        generic=lower.rstrip('?') in {'did removal fail','did you remove it','was it removed','has it been removed','did deletion fail','did you delete it'}
        if not matching and not generic:return None
        receipt=next(iter(matching or receipts),None)
        if receipt:
            return ('The removal receipt confirms '+receipt['title']+' (ref '+receipt['target_id'][:8]+') was removed. '
                +('That record is still recoverably removed. Another same-title record is a different item.' if receipt['removed'] else
                  'Its current record is active again; that later state does not invalidate the original removal receipt.'))
        return 'I could not find a committed removal receipt in the bounded action history. I won’t infer failure or success from the number of similar titles.'
    follow=bool(re.fullmatch(r'(?:(?:the|choose|use|select|complete|remove|delete|mark)\s+)*(?:first|second|third|1|2|3|older|oldest|newer|newest)(?:\s+one)?(?:\s+(?:as )?(?:complete|completed|done))?',lower)
        or re.search(r'\b(?:other|remaining)\b',lower)
        or lower in {'remove it','delete it','mark it complete','mark it as complete','complete it','that one','this one'})
    if state and data.get('needs_batch_date') and re.fullmatch(r'today|yesterday|\d{4}-\d{2}-\d{2}',lower):
        from .telegram_facts import _actual_date
        rows=_selection_rows(session,settings,data)
        if rows is None:return 'The batch records changed. Please request a current preview; nothing changed.'
        try:on=_actual_date(text,timezone_name)
        except ValueError:return 'Please provide a valid past or current completion date. Nothing changed.'
        items=data['parameters']['batch_items']
        for item in items:
            if item['operation']=='commitment_complete' and not item['parameters'].get('actual_start'):
                item['parameters']['completed_on']=on
        state.status='completed'
        return _batch_preview(session,settings,source_id,items,rows)
    if state and data.get('needs_date') and re.fullmatch(r'today|yesterday|\d{4}-\d{2}-\d{2}',lower):
        rows=_selection_rows(session,settings,data)
        if not rows:return 'That item changed while the date was pending. Please ask to complete its current record again.'
        result=_complete(session,settings,source_id,rows,text,timezone_name,data.get('parameters'))
        state.status='completed';return result
    if state and follow:
        rows=_selection_rows(session,settings,data)
        if rows is None:return 'The choices changed since that question. Please request a fresh list; nothing changed.'
        selected=_choice(text,rows,data)
        if not selected:return 'Which of these records do you mean?\n'+_describe(rows)
        operation=('commitment_remove' if re.match(r'^(?:remove|delete)\b',lower) else
                   'commitment_complete' if re.match(r'^(?:mark|complete)\b',lower) else data['operation'])
        data['selected_ids']=[r.commitment_id for r in selected];data['last_source_id']=source_id
        data['revision']+=1;_save(state,settings,data)
        result=_execute_selection(session,settings,source_id,operation,selected,text,timezone_name,parameters=data.get('parameters'))
        # Refresh after a canonical completion so 'the other one' retains identity.
        for item in data['candidates']:
            if item['id'] in data['selected_ids']:item['revision']=selected[0].revision
        _save(state,settings,data);return result
    if follow and not state and not re.search(r'\bany\s+(?:one|of them)\b',lower):
        return 'I don’t have current, verified choices for that selection. Which commitment do you mean? Nothing changed.'
    # Explicit delegated choice is a mixed, exact, atomic preview, never title deduplication.
    if re.search(r'\bany\s+(?:one|of them)\b',lower) and re.search(r'\b(?:complete|completed|done)\b',lower) and re.search(r'\b(?:delete|remove)\b.*\bother\b',lower):
        rows=([r for r in owned_rows(session,settings) if r.commitment_id in {c['id'] for c in data['candidates']}] if data else [])
        if not rows:
            groups={}
            for r in owned_rows(session,settings):
                if r.status not in {'completed','cancelled'}:groups.setdefault(r.title.casefold(),[]).append(r)
            pairs=[group for group in groups.values() if len(group)==2]
            rows=pairs[0] if len(pairs)==1 else []
        if len(rows)!=2:return 'I can choose between two duplicates, but need the matching pair first. Which commitment title do you mean?'
        from .telegram_facts import _actual_date
        items=[{'operation':'commitment_complete','parameters':{'commitment_id':rows[0].commitment_id,'revision':rows[0].revision,'completed_on':_actual_date(text,timezone_name)}},
               {'operation':'commitment_remove','parameters':{'commitment_id':rows[-1].commitment_id,'revision':rows[-1].revision}}]
        _remember(session,settings,source_id,'commitment_complete',rows,selected=[rows[0].commitment_id])
        return _batch_preview(session,settings,source_id,items,rows)
    subject=completion_subject(text)
    operation='commitment_complete' if subject else None
    removal=re.fullmatch(r'(?:(?:please|can you|could you)\s+)*(?:/delete|/remove|delete(?: commitment)?|remove(?: commitment)?|restore(?: commitment)?)\s+(.+)',text.strip(),re.I)
    if removal:
        operation='commitment_restore' if re.search(r'\brestore\b',text,re.I) else 'commitment_remove';subject=removal[1]
    parameters={};completion_text=text
    if actions:
        relevant=[a for a in actions if a.operation in EXISTING and _owner_span(text,a.source_span)]
        if len(relevant)>1:
            resolved=[]
            for a in relevant:
                matches=candidates(session,settings,a.target or '',a.operation)
                if len(matches)!=1:return 'One requested action has an ambiguous target. Please identify '+(a.target or 'the item')+'. Nothing in this action batch changed.'
                params={'commitment_id':matches[0].commitment_id,'revision':matches[0].revision}
                if a.actual_start:params['actual_start']=a.actual_start.isoformat()
                if a.actual_end:params['actual_end']=a.actual_end.isoformat()
                operation=a.operation
                if operation in {'commitment_schedule','commitment_reschedule','commitment_cancel'}:
                    row=matches[0];params.update(title=row.title,pillar=row.pillar)
                    if operation!='commitment_cancel':
                        if not a.scheduled_start or not a.scheduled_end:
                            return 'What start and end time should I use for '+row.title+'? Nothing in this batch changed.'
                        params.update(start=a.scheduled_start.isoformat(),end=a.scheduled_end.isoformat())
                        operation='commitment_reschedule'
                resolved.append({'operation':operation,'parameters':params})
            if all(a['operation']=='commitment_complete' for a in resolved):
                notes=[]
                for a in resolved:
                    row=next(r for r in owned_rows(session,settings) if r.commitment_id==a['parameters']['commitment_id'])
                    notes.append(_complete(session,settings,source_id,[row],text,timezone_name,
                        {k:v for k,v in a['parameters'].items() if k in {'actual_start','actual_end'}}))
                return '\n'.join(notes)
            ids={i['parameters']['commitment_id'] for i in resolved}
            return _batch_preview(session,settings,source_id,resolved,[r for r in owned_rows(session,settings) if r.commitment_id in ids])
        if relevant:
            a=relevant[0];operation=a.operation;subject=a.target or subject
            completion_text=a.source_span
            parameters={k:getattr(a,k) for k in ('actual_start','actual_end') if getattr(a,k)}
            if a.scheduled_start:parameters['start']=a.scheduled_start.isoformat()
            if a.scheduled_end:parameters['end']=a.scheduled_end.isoformat()
    if operation not in EXISTING:return None
    authority_text=completion_text if actions else text
    if re.search(r"\b(?:not|never|didn't|didn’t|haven't|haven’t|maybe)\b",authority_text,re.I) or '?' in authority_text and not re.match(r'^(?:can|could) you',authority_text,re.I):return None
    from .permissions import require
    try:require(session,settings,'explicit_logging' if operation=='commitment_complete' else 'commitment_changes')
    except ValueError:return 'That operation is disabled in your assistant permissions. Nothing changed.'
    rows=candidates(session,settings,subject or '',operation)
    if not rows:
        from .telegram_actions import reminder_target
        target=reminder_target(session,settings,message,text)
        if target:rows=[target]
    if not rows:
        if not actions and operation=='commitment_complete' and re.match(r'^i\s+(?:have\s+)?(?:completed|finished)\b',text,re.I):
            return None  # A standalone activity report is not an existing-item request.
        return 'I couldn’t identify an existing commitment to '+('complete' if operation=='commitment_complete' else 'remove or restore')+'. Which item do you mean? I have not created a replacement.'
    if len(rows)>1:
        _,state_data=_remember(session,settings,source_id,operation,rows,parameters=parameters)
        record_outcome(session,settings,source_id,operation,state_revision=state_data['revision'])
        return 'Which exact record do you mean? You can say first, second, older or newer.\n'+_describe(rows)
    state,data=_remember(session,settings,source_id,operation,rows,selected=[rows[0].commitment_id],parameters=parameters)
    result=_execute_selection(session,settings,source_id,operation,rows,completion_text,timezone_name,parameters=parameters)
    # _complete can replace this state with a date question; do not overwrite it.
    if state.status!='superseded' and not (_decode(state,settings) or {}).get('needs_date'):
        data['candidates'][0]['revision']=rows[0].revision
        _save(state,settings,data)
    return result
