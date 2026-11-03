"""Deterministic accountability policies. No models, banking, XP or new scheduler.

JobRun tracks workflow/user resolution separately from immutable delivery slots.
Encrypted CoachAction records retain policy, check-ins and clarification history.
All caller transactions must commit their outbox and canonical changes together.
"""
import base64
import re
import uuid
from collections import defaultdict
from datetime import date,datetime,time,timedelta,timezone
from typing import Literal
from urllib.parse import urlparse
from zoneinfo import ZoneInfo
from pydantic import BaseModel,ConfigDict,Field,StrictInt,field_validator
from sqlalchemy import select
from ..models import CoachAction,JobRun,Profile,Event,Commitment,Metric,ProjectionOutbox,ReportPeriod,ReportRevision,utc_now
from ..operational_time import ensure_aware
from .owner_lock import lock_owner
from .permissions import require,policy as permissions
from .event_store import canonical_hash,queue_projection
from .routine import routine_preferences,is_quiet

ZONE=ZoneInfo('Asia/Karachi')
KINDS=('morning','evening','journal','screen_time','finance','report')
OPS={'checkin_submit','notification_policy','notification_control','finance_question','journal_equivalent'}

class Strict(BaseModel):model_config=ConfigDict(extra='forbid')
class Window(Strict):
    initial:str=Field(pattern=r'^(?:[01]\d|2[0-3]):[0-5]\d$')
    followup_minutes:list[StrictInt]=Field(max_length=4)
    expiry_minutes:int=Field(strict=True,ge=30,le=2880)
    @field_validator('followup_minutes')
    @classmethod
    def ordered(cls,v):
        if any(type(x)!=int or x<=0 or x>2880 for x in v) or v!=sorted(set(v)):raise ValueError('Distinct increasing positive follow-up offsets required')
        return v
class Policy(Strict):
    daily_limit:int=Field(default=15,strict=True,ge=3,le=15)
    journal:Window=Field(default_factory=lambda:Window(initial='19:30',followup_minutes=[30,75,780,1080],expiry_minutes=1170))
    morning:Window|None=None
    evening:Window|None=None
    screen_time_followup:bool=True
    finance_digest:bool=True
    reports:bool=True
    low_funds_minor:dict[str,StrictInt]=Field(default_factory=dict)
    assistant_url:str='https://chatgpt.com/'
    approval_profile:Literal['standard','bulk_review']='bulk_review'
    @field_validator('assistant_url')
    @classmethod
    def safe_url(cls,v):
        u=urlparse(v)
        if u.scheme!='https' or u.netloc!='chatgpt.com' or u.query or u.fragment or not (u.path in {'','/'} or re.fullmatch(r'/c/[A-Za-z0-9-]+/?',u.path)):raise ValueError('Use the existing HTTPS ChatGPT conversation or home URL only')
        return v
    @field_validator('low_funds_minor')
    @classmethod
    def thresholds(cls,v):
        from .finance import EXPONENTS,MAX_MONEY
        if any(k not in EXPONENTS or type(n)!=int or not 0<=n<=MAX_MONEY for k,n in v.items()):raise ValueError('Explicit currency-specific integer thresholds required')
        return v
class PolicyChange(Strict):
    expected_revision:int=Field(strict=True,ge=0)
    preferences:Policy
class Checkin(Strict):
    kind:Literal['morning','evening']
    on:date
    response:str=Field(min_length=1,max_length=12000)
    state:Literal['partial','completed']='completed'
    expected_revision:int=Field(default=0,strict=True,ge=0)
    source_references:list[str]=Field(default_factory=list,max_length=16)
    rest_day:bool=False
class Control(Strict):
    workflow_id:str
    expected_revision:int=Field(strict=True,ge=1)
    action:Literal['snooze','dismiss','acknowledge']
    minutes:int=Field(default=60,strict=True,ge=5,le=1440)
class Equivalent(Strict):
    on:date
    document_id:str
    expected_revision:int=Field(strict=True,ge=1)
    explanation:str=Field(min_length=1,max_length=500)
class Question(Strict):
    question_id:str|None=None
    expected_revision:int=Field(default=0,strict=True,ge=0)
    kind:Literal['unrecorded','cash_difference','category','duplicate','subscription']='category'
    on:date
    explanation:str=Field(min_length=1,max_length=2000)
    source_reference:str=Field(min_length=1,max_length=300)
    account_id:str|None=None
    amount_minor:int|None=Field(default=None,strict=True,gt=0,le=2_000_000_000_000)
    currency:str='PKR'
    state:Literal['open','resolved','dismissed']='open'
    resolved_transaction_id:str|None=None
    candidate_id:str|None=Field(default=None,max_length=64)

def pack(v,s):
    from .chatgpt_gateway import pack
    return pack(v,s)
def body(r,s):
    from .chatgpt_gateway import unpack
    return unpack(r.proposal['ciphertext'],s)
def keyed(db,s,key):return db.scalar(select(CoachAction).where(CoachAction.user_id==s.user_id,CoachAction.idempotency_key==key))
def private_rows(db,s,kind,cap=1000):
    rows=list(db.scalars(select(CoachAction).where(CoachAction.user_id==s.user_id,CoachAction.action_type==kind).order_by(CoachAction.created_at.desc()).limit(cap+1)))
    if len(rows)>cap:raise ValueError('Accountability query capacity reached; narrow/archive through an approved workflow')
    return rows
def store(db,s,kind,key,p,row=None):
    if row:
        old=CoachAction(user_id=s.user_id,action_type='accountability_history',status='retained',idempotency_key='accountability-history:'+row.action_id+':'+str(row.proposal['revision']),proposal={'ciphertext':pack(body(row,s),s)})
        db.add(old);revision=row.proposal['revision']+1
    else:
        row=CoachAction(user_id=s.user_id,action_type=kind,idempotency_key=key,status='retained',proposal={});db.add(row);revision=1
    row.proposal={'revision':revision,'ciphertext':pack(p,s)};db.flush();return row
def policy(db,s):
    row=keyed(db,s,'accountability-policy')
    return (Policy.model_validate(body(row,s)) if row else Policy()),row.proposal['revision'] if row else 0
def enabled(s):return s.accountability_notifications_enabled and s.accountability_effective_at is not None
def cutover(s,now):return s.accountability_effective_at is not None and ensure_aware(now)>=ensure_aware(s.accountability_effective_at)
def active(s,now):return enabled(s) and cutover(s,now)
def validate(db,s,op,raw):
    schema={'notification_policy':PolicyChange,'checkin_submit':Checkin,'notification_control':Control,'finance_question':Question,'journal_equivalent':Equivalent}[op]
    p=schema.model_validate(raw).model_dump(mode='json')
    require(db,s,'note_changes' if op=='journal_equivalent' else 'explicit_logging' if op in {'checkin_submit','finance_question'} else 'routine_outreach')
    if p.get('on') and date.fromisoformat(p['on'])>utc_now().astimezone(ZONE).date():raise ValueError('Future responses are not observations')
    from ..privacy import deterministic_privacy
    if deterministic_privacy(str(p)).value=='local_only':raise ValueError('Local-only material cannot enter cloud accountability')
    if op=='journal_equivalent':
        from .journals import read_legacy
        doc=read_legacy(db,s,p['document_id'])
        if doc['revision']!=p['expected_revision']:raise ValueError('Original document changed; preview its current revision')
    elif op=='notification_policy':
        if policy(db,s)[1]!=p['expected_revision']:raise ValueError('Policy changed; refresh preview')
        for v in (p['preferences'].get(k) for k in ('morning','evening','journal')):
            if v and any(n>=v['expiry_minutes'] for n in v['followup_minutes']):raise ValueError('Follow-ups must precede workflow expiry')
    elif op=='checkin_submit':
        row=keyed(db,s,'checkin:'+p['kind']+':'+p['on'])
        if (row.proposal['revision'] if row else 0)!=p['expected_revision']:raise ValueError('Check-in changed; read its current revision')
        for ref in p['source_references']:
            from ..models import Conversation
            r=db.get(Conversation,ref) or db.get(Event,ref) or db.get(CoachAction,ref)
            if not r or r.user_id!=s.user_id:raise ValueError('Source reference unavailable')
    elif op=='notification_control':workflow(db,s,p['workflow_id'],p['expected_revision'])
    else:
        from .finance import account,owned,Currency
        Currency(currency=p['currency'])
        if p['account_id'] and account(db,s,p['account_id'],False)[1]['currency']!=p['currency']:raise ValueError('Account currency mismatch')
        if p['resolved_transaction_id']:
            from .finance import body as finance_body
            transaction=finance_body(owned(db,s,p['resolved_transaction_id'],'transaction'),s)
            if transaction['currency']!=p['currency'] or p['account_id'] and p['account_id'] not in {transaction.get('account_id'),transaction.get('other_account_id')}:raise ValueError('Resolution transaction does not match the question account/currency')
        if p['question_id']:
            row=db.get(CoachAction,p['question_id'])
            if not row or row.user_id!=s.user_id or row.action_type!='finance_question' or row.proposal['revision']!=p['expected_revision']:raise ValueError('Question changed or unavailable')
        elif p['expected_revision'] or p['state']!='open' and not p['candidate_id']:raise ValueError('New questions start open without an existing revision')
        if p['candidate_id'] and p['candidate_id'] not in {x['candidate_id'] for x in finance_context(db,s,date.fromisoformat(p['on']))['subscription_candidates']}:raise ValueError('Subscription candidate changed or unavailable')
    return p
def execute(db,s,op,raw,source):
    lock_owner(db,s.user_id);prior=keyed(db,s,'accountability-receipt:'+source)
    if prior:return body(prior,s)
    p=validate(db,s,op,raw)
    if op=='notification_control':result=control(db,s,p)
    else:
        if op=='journal_equivalent':kind='journal_equivalence';key='journal-equivalence:'+p['on']+':'+p['document_id'];row=keyed(db,s,key);value=p
        elif op=='notification_policy':kind='notification_policy';key='accountability-policy';row=keyed(db,s,key);value=p['preferences']
        elif op=='checkin_submit':kind='checkin_record';key='checkin:'+p['kind']+':'+p['on'];row=keyed(db,s,key);value=p
        else:
            kind='finance_question';key='finance-question:'+source;row=db.get(CoachAction,p['question_id']) if p['question_id'] else None;value=p
        row=store(db,s,kind,key,value,row)
        if op=='finance_question' and p.get('candidate_id') and p['state']!='open':
            store(db,s,'subscription_review','subscription-reviewed:'+p['candidate_id'],{'question_id':row.action_id,'state':p['state']})
        result={'type':op,'record_id':row.action_id,'revision':row.proposal['revision'],'state':'canonical_saved','new_xp':0,'new_activities':0,'delivery_state':'not_requested'}
        if op=='checkin_submit':
            result.update(kind=p['kind'],on=p['on'],completion=p['state']);resolve_workflows(db,s,utc_now())
        if op=='journal_equivalent':resolve_workflows(db,s,utc_now())
    store(db,s,'accountability_receipt','accountability-receipt:'+source,result);return result
def workflow(db,s,identity,revision=None):
    r=db.get(JobRun,identity,populate_existing=True)
    if not r or r.job_name!='accountability_workflow' or r.detail.get('owner')!=s.user_id:raise ValueError('Notification unavailable')
    if revision is not None and r.detail['revision']!=revision:raise ValueError('Notification changed; refresh')
    return r
def control(db,s,p,now=None):
    now=ensure_aware(now or utc_now());r=workflow(db,s,p['workflow_id'],p['expected_revision'])
    if r.status in {'completed','dismissed','expired'}:return {'type':'notification_control','workflow_id':r.run_id,'state':r.status,'revision':r.detail['revision']}
    expiry=ensure_aware(datetime.fromisoformat(r.detail['expires_at']))
    action=p['action'];snooze=min(now+timedelta(minutes=p['minutes']),expiry)
    state='expired' if now>=expiry else 'dismissed' if action=='dismiss' else 'snoozed' if action=='snooze' else r.status
    r.status=state;r.detail={**r.detail,'revision':r.detail['revision']+1,'acknowledged_at':now.isoformat(),**({'snoozed_until':snooze.isoformat()} if action=='snooze' else {})}
    if state in {'dismissed','expired'}:r.finished_at=now
    return {'type':'notification_control','workflow_id':r.run_id,'state':state,'revision':r.detail['revision'],'user_completion':False}
def checkin(db,s,kind,on):
    row=keyed(db,s,'checkin:'+kind+':'+str(on))
    return {'record_id':row.action_id,'revision':row.proposal['revision'],**body(row,s)} if row else None
def complete(db,s,r):
    d=r.detail;kind=d['kind'];on=d['on']
    if kind in {'morning','evening'}:
        p=checkin(db,s,kind,on);return bool(p and p['state']=='completed')
    if kind=='journal':
        from ..vault_models import VaultDocument,CloudVault
        vault=db.scalar(select(CloudVault).where(CloudVault.user_id==s.user_id))
        if not vault:return False
        for row in private_rows(db,s,'journal_record'):
            p=body(row,s)
            if p['on']==on and row.status=='completed' and p.get('documents',{}).get('original'):
                doc=db.get(VaultDocument,p['documents']['original'])
                if doc and doc.vault_id==vault.vault_id and not doc.archived:return True
        for row in private_rows(db,s,'journal_equivalence'):
            p=body(row,s)
            if p['on']==on:
                doc=db.get(VaultDocument,p['document_id'])
                if doc and doc.vault_id==vault.vault_id and not doc.archived and doc.revision==p['expected_revision']:return True
        return False
    if kind=='screen_time':return keyed(db,s,'screen-day:'+on) is not None
    return False
def resolve_workflows(db,s,now):
    for r in db.scalars(select(JobRun).where(JobRun.job_name=='accountability_workflow',JobRun.detail['owner'].as_string()==s.user_id,JobRun.status.not_in(['completed','dismissed','expired']))):
        if complete(db,s,r):r.status='completed';r.finished_at=now;r.detail={**r.detail,'revision':r.detail['revision']+1,'completed_from':'canonical_record'}
        elif ensure_aware(datetime.fromisoformat(r.detail['expires_at']))<=now:r.status='expired';r.finished_at=now
def root(db,s,kind,on,subject,expiry,version):
    identity=str(uuid.uuid5(uuid.NAMESPACE_URL,f'accountability:{s.user_id}:{kind}:{on}:{subject}'))
    r=db.get(JobRun,identity)
    if not r:
        r=JobRun(run_id=identity,job_name='accountability_workflow',status='scheduled',detail={'owner':s.user_id,'kind':kind,'on':str(on),'subject':subject,'timezone':'Asia/Karachi','expires_at':expiry.isoformat(),'policy_revision':version,'revision':1})
        db.add(r);db.flush()
    return r
def suppression(db,s,now,r=None):
    if not active(s,now):return 'engine_inactive'
    if not permissions(db,s).routine_outreach:return 'permission_disabled'
    prefs=routine_preferences(db,s);local=now.astimezone(ZONE);p=db.get(Profile,s.user_id)
    if is_quiet(local,prefs):return 'quiet_hours'
    if p:
        sleep=(p.profile_data or {}).get('sleep_until')
        if p.checkins_paused_until and ensure_aware(p.checkins_paused_until)>now:return 'paused'
        if sleep and ensure_aware(datetime.fromisoformat(sleep))>now:return 'sleeping'
        if r and r.detail['kind']=='morning' and (p.profile_data or {}).get('rest_day_operational_date')==r.detail['on']:return 'rest_day'
    from .conversation_history import owned_conversations
    recent=[x for x in owned_conversations(db,s.user_id,40) if x.role=='user' and x.privacy_class!='local_only' and ensure_aware(x.created_at)>=now-timedelta(hours=24)]
    if permissions(db,s).read_records:
        from .conversation_history import decrypt_history
        from conversation_state import state_from_messages
        messages=[]
        for x in recent:
            try:
                text=decrypt_history(x.ciphertext,s).decode() if x.ciphertext and prefs['private_telegram_recall'] else x.content if x.privacy_class=='non_sensitive' else ''
                if text:messages.append({'timestamp':x.created_at,'content':text})
            except (ValueError,UnicodeError):continue
        if state_from_messages(messages,now).status=='going_to_sleep':return 'sleeping'
    if any(ensure_aware(x.created_at)>now-timedelta(minutes=10) for x in recent):return 'active_conversation'
    return None
def windows(db,s,on,p):
    prefs=routine_preferences(db,s)
    default={'morning':Window(initial=prefs['morning'],followup_minutes=[60,180,360,540],expiry_minutes=720),'evening':Window(initial=prefs['evening'],followup_minutes=[30,690,870,1050],expiry_minutes=1110),'journal':p.journal}
    for kind in ('morning','evening','journal'):
        v=getattr(p,kind) or default[kind];h,m=map(int,v.initial.split(':'));initial=datetime.combine(on,time(h,m),ZONE)
        times=[initial+timedelta(minutes=n) for n in [0,*v.followup_minutes]];expiry=initial+timedelta(minutes=v.expiry_minutes)
        yield kind,times,expiry
    times=[datetime.combine(on+timedelta(days=1),time(10),ZONE)]
    if p.screen_time_followup:times.append(datetime.combine(on+timedelta(days=1),time(18),ZONE))
    yield 'screen_time',times,datetime.combine(on+timedelta(days=1),time(20),ZONE)

def finance_context(db,s,on,currency='PKR'):
    from . import finance as f
    questions=[]
    for row in private_rows(db,s,'finance_question'):
        p=body(row,s)
        if p['state']=='open':questions.append({**p,'question_id':row.action_id,'revision':row.proposal['revision']})
    args={'month':str(on)[:7],'currency':currency,**({'date_from':str(on-timedelta(days=7)),'date_to':str(on-timedelta(days=1))} if on.weekday()==6 else {})}
    v=f.read(db,s,args);thresholds=policy(db,s)[0].low_funds_minor;low=[];evaluable=[]
    for currency,threshold in thresholds.items():
        accounts=[a for a in v['accounts'] if a['currency']==currency and a['active'] and a['kind'] in {'cash','bank','custody'}]
        if accounts and all(a['balance_known'] for a in accounts):
            evaluable.append(currency)
            liquid=sum(int(a['balance_minor'])*( -1 if a['kind']=='custody' else 1) for a in accounts)
            if liquid<threshold:low.append(currency)
    obligations=[o for o in v['obligations'] if o['occurrence_due_on']<=str(on+timedelta(days=7)) and (o['remaining_minor'] is None or int(o['remaining_minor'])>0)]
    # Candidates only: actual recorded matching card/bank charges, never a subscription declaration.
    charges=defaultdict(list)
    for row in f.rows(db,s,'transaction'):
        t=f.body(row,s)
        if row.status=='posted' and t['kind']=='expense' and t.get('counterparty') and any(a['record_id']==t['account_id'] and a['kind']=='bank' for a in v['accounts']):charges[(t['account_id'],t['currency'],t['amount_minor'],t['counterparty'].casefold())].append(t['on'])
    recurring=[]
    for key,days in charges.items():
        dates=sorted(set(date.fromisoformat(d) for d in days))
        if len(dates)>=3 and all(25<=(b-a).days<=35 for a,b in zip(dates[-3:],dates[-2:])):
            token=canonical_hash(key)[:24];dismissed=keyed(db,s,'subscription-reviewed:'+token)
            if not dismissed:recurring.append({'candidate_id':token,'account_id':key[0],'currency':key[1],'amount_minor':str(key[2]),'counterparty':key[3],'dates':[str(x) for x in dates[-3:]],'state':'unverified_candidate'})
    pending=[c for c in low if not keyed(db,s,'low-funds:'+c) or body(keyed(db,s,'low-funds:'+c),s)['state']!='alerted']
    return {'questions':questions,'upcoming_obligations':obligations,'low_funds_currencies':low,'low_funds_pending_alert':pending,'threshold_evaluable':evaluable,'subscription_candidates':recurring,'recorded_summary':v['summary'],'period':v['period'],'currency':v['currency'],'coverage':'Recorded ledger only; no bank or journal extraction. Net cash flow excludes balance-reconciliation adjustments. Each currency must be queried separately.'}
def nonempty_finance(db,s,on):
    v=finance_context(db,s,on);return bool(v['questions'] or v['upcoming_obligations'] or v['low_funds_pending_alert'] or v['subscription_candidates'])
def recent_health(db,s,on,now):
    """Source-separated, bounded observations; receipt time is not measurement freshness."""
    now=ensure_aware(now).astimezone(timezone.utc);oldest=now-timedelta(hours=24)
    rows=db.scalars(select(Metric).join(Event,Event.event_id==Metric.event_id).where(
        Event.user_id==s.user_id,Metric.operational_date.between(on-timedelta(days=1),on),
        Metric.metric_name.in_(['sleep_duration','time_in_bed','steps']),
        Metric.time_end_utc>=oldest,Metric.time_end_utc<=now,
        Metric.value_number.is_not(None)).order_by(Metric.time_end_utc.desc(),Metric.created_at.desc(),Metric.metric_id).limit(100))
    selected={}
    for m in rows:
        if m.metric_name=='steps' and m.operational_date!=on:continue
        if not oldest<=ensure_aware(m.time_end_utc)<=now:continue
        if ensure_aware(m.time_start_utc)>ensure_aware(m.time_end_utc):continue
        if not m.value_number.is_finite() or m.value_number<0:continue
        key=(m.metric_name,m.source)
        if key in selected:continue
        selected[key]={'metric':m.metric_name,'value':m.value_number,'unit':m.unit,'source':m.source,
            'on':str(m.operational_date),'time_start':ensure_aware(m.time_start_utc).isoformat(),
            'time_end':ensure_aware(m.time_end_utc).isoformat(),'age_hours':round((now-ensure_aware(m.time_end_utc)).total_seconds()/3600,1)}
    return list(selected.values())[:6]

def context(db,s,kind,on,now=None):
    require(db,s,'read_records');on=date.fromisoformat(str(on))
    if kind=='finance':return finance_context(db,s,on)
    from .pulse_state import effective_pulse
    pulse=effective_pulse(db,s.user_id,on)
    result={'on':str(on),'kind':kind,'record':checkin(db,s,kind,on) if kind in {'morning','evening'} else None,'unanswered':[k for k in ('mood','energy','stress') if pulse is None or getattr(pulse,k) is None]}
    rows=list(db.scalars(select(Commitment).join(Event,Event.event_id==Commitment.event_id).where(Event.user_id==s.user_id,Commitment.archived_at.is_(None),Commitment.status.in_(['confirmed','in_progress'])).order_by(Commitment.created_at).limit(100)))
    result['open_commitments']=[{'id':r.commitment_id,'revision':r.revision,'title':r.title,'pillar':r.pillar,'scheduled_start':r.scheduled_start_utc.isoformat() if r.scheduled_start_utc else None} for r in rows if not r.scheduled_start_utc or ensure_aware(r.scheduled_start_utc).astimezone(ZONE).date()==on][:12]
    result['health']=recent_health(db,s,on,now or utc_now())
    result['health_coverage']='Latest per metric/source, measured within 24 hours; no combined competing sources. Time in Bed is not measured sleep. Missing observations are unknown.'
    from .coaching_loop import quests
    result['accepted_quests']=quests(db,s,{'on':str(on)})['quests']
    result['guidance']='Owner chooses priorities/focus; app usage is not proven study. Short or rest-day answers are valid. Save a dated check-in receipt; journals and optional ratings remain separate. Review accepted quests if useful; suggestions never become active automatically.'
    return result
def prompt(db,s,r,now=None):
    k=r.detail['kind'];on=r.detail['on'];ref=r.run_id
    lead={'morning':'Morning check-in: choose one focus and review today’s priorities/CA plans. Mood, energy and stress are optional.','evening':'Evening check-in: what got done, what remains, what got in the way, or was it rest? What lesson carries forward? Add missing ratings if useful.','journal':'Have you journaled? Speak freely in ChatGPT about what happened, what you felt and what you learned.','screen_time':'Log your iPhone Screen Time: total usage, optionally top apps, pickups and notifications. A screenshot or supplied figures is enough.','finance':'Your private financial review has unresolved questions or confirmed obligations. Open Assistant for the details.','report':'Your published Ahsan OS review is ready.'}[k]
    if k in {'morning','evening'} and permissions(db,s).read_records:
        ctx=context(db,s,k,on,now)
        lead=('Morning check-in: what is your one focus today?' if k=='morning' else 'Evening check-in: what got done, what remains, what got in the way, or was it rest? What lesson carries forward?')
        if ctx['unanswered']:lead+=' If useful, add '+', '.join(ctx['unanswered'])+' from 0–10.'
        agenda=[c for c in ctx['open_commitments'] if c['scheduled_start'] or c['pillar']=='ca_studies'] if k=='morning' else ctx['open_commitments']
        if agenda:lead+='\n'+('Scheduled / CA plans: ' if k=='morning' else 'Open items: ')+'; '.join(c['title'][:100] for c in agenda[:3])+'.'
        if k=='morning':
            health=[m for m in ctx['health'] if m['metric'] in {'sleep_duration','time_in_bed'}]
            health.sort(key=lambda m:(m['metric']!='sleep_duration',m['age_hours'],m['source']))
            if health:
                m=health[0];label='Recorded sleep duration' if m['metric']=='sleep_duration' else 'Time in Bed (not measured sleep)'
                value=format(m['value'].normalize(),'f')
                lead+=f"\n{label}: {value} {m['unit'] or '(unit unspecified)'}; source {m['source']}, measurement ended {m['age_hours']:g}h ago."
    if k=='report':
        report=db.get(ReportPeriod,r.detail['subject']);revision=db.get(ReportRevision,r.detail.get('report_revision'))
        if not report or not revision:return None
        lead=f'Your Ahsan OS {report.period_type} review is ready: {report.period_start}–{report.period_end}. Published revision {revision.revision_number}. Ask ChatGPT to review it with your records and context.'
    if k=='finance' and date.fromisoformat(on).weekday()==6:lead='Your weekly private financial digest is ready. Ask Assistant for recorded income, spending, balance changes and unresolved questions.'
    return f'{lead}\nFor {on} (Asia/Karachi). Open ChatGPT; use Ahsan OS reminder {ref}.'

def slot(db,s,r,index,due,expiry,version,now):
    identity=str(uuid.uuid5(uuid.NAMESPACE_URL,f'accountability-slot:{r.run_id}:{index}'))
    row=db.get(JobRun,identity)
    if not row:
        row=JobRun(run_id=identity,job_name='accountability_slot',status='scheduled',detail={'owner':s.user_id,'workflow_id':r.run_id,'slot':index,'due_at':due.isoformat(),'expires_at':expiry.isoformat(),'policy_revision':version,'callback_token':uuid.uuid4().hex})
        db.add(row);db.flush()
    if row.status not in {'scheduled','deferred'}:return None
    if expiry<=now:row.status='expired';row.detail={**row.detail,'reason':'slot_expired'};return None
    if due>now:return None
    if complete(db,s,r):r.status='completed';return None
    if r.status in {'completed','dismissed','expired'}:row.status='suppressed';return None
    if r.detail.get('snoozed_until') and datetime.fromisoformat(r.detail['snoozed_until'])>now:return None
    reason=suppression(db,s,now,r)
    if reason:
        row.status='suppressed' if reason in {'rest_day','permission_disabled'} else 'deferred';row.detail={**row.detail,'reason':reason};return None
    # Cross-version initial transport prevents a second initial, but is not user completion.
    if index==0 and r.detail['kind'] in {'morning','evening'}:
        if any(j.payload.get('checkin_kind')==r.detail['kind'] and j.payload.get('pulse_date')==r.detail['on'] for j in db.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id==s.user_id,ProjectionOutbox.target=='telegram',ProjectionOutbox.status.in_(['pending','processing','completed','delivery_unknown'])))):
            row.status='suppressed';row.detail={**row.detail,'reason':'legacy_initial_exists'};return None
    row.status='eligible'
    return row
def schedule(db,s,now=None):
    now=ensure_aware(now or utc_now()).astimezone(ZONE)
    if not active(s,now):return 0
    lock_owner(db,s.user_id);p,version=policy(db,s);resolve_workflows(db,s,now);today=now.date();activation=ensure_aware(s.accountability_effective_at).astimezone(ZONE)
    candidates=[]
    if p.low_funds_minor:
        fv=finance_context(db,s,today)
        for currency in fv['threshold_evaluable']:
            key='low-funds:'+currency;previous=keyed(db,s,key)
            if currency not in fv['low_funds_currencies'] and previous and body(previous,s)['state']!='closed':store(db,s,'low_funds_episode',key,{'state':'closed'},previous)
    for on in (today-timedelta(days=1),today):
        if on<activation.date():continue
        for kind,times,expiry in windows(db,s,on,p):
            r=root(db,s,kind,on,'daily',expiry,version)
            if r.detail['policy_revision']!=version:r.status='expired';r.detail={**r.detail,'reason':'policy_changed'};continue
            for i,due in enumerate(times):
                if due<activation:continue
                exp=min(times[i+1] if i+1<len(times) else expiry,due+timedelta(hours=2),expiry)
                row=slot(db,s,r,i,due,exp,version,now)
                if row:candidates.append((r,row))
    if p.finance_digest:
        due=datetime.combine(today,time(18),ZONE)
        if due>=activation and due<=now<due+timedelta(hours=2) and (today.weekday()==6 or nonempty_finance(db,s,today)):
            r=root(db,s,'finance',today,'daily',due+timedelta(hours=2),version);row=slot(db,s,r,0,due,due+timedelta(hours=2),version,now)
            if row:candidates.append((r,row))
    if p.reports:
        for report in db.scalars(select(ReportPeriod).where(ReportPeriod.user_id==s.user_id,ReportPeriod.published_at>=activation,ReportPeriod.state.in_(['published_quantitative','published_enriched']))):
            # A replacement host can finish an older collecting report. Its
            # publication is valid, but is not authorization to replay an alert.
            if s.worker_jobs_not_before is not None:
                from .report_periods_v2 import publication_at
                from .reporting import first_sunday_after
                expected=publication_at(report) or datetime.combine(first_sunday_after(report.period_end),time(17),ZoneInfo(report.operational_timezone))
                if ensure_aware(expected)<ensure_aware(s.worker_jobs_not_before):continue
            rev=db.scalar(select(ReportRevision).where(ReportRevision.report_id==report.report_id).order_by(ReportRevision.revision_number).limit(1))
            if not rev:continue
            due=ensure_aware(report.published_at);expiry=due+timedelta(days=7)
            r=root(db,s,'report',report.period_end,report.report_id,expiry,version);r.detail={**r.detail,'report_revision':rev.revision_id}
            row=slot(db,s,r,0,due,expiry,version,now)
            if row:candidates.append((r,row))
    candidates.sort(key=lambda x:(0 if x[0].detail['kind'] in {'morning','evening','journal'} and x[1].detail['slot']==0 else 1 if x[0].detail['kind'] in {'morning','evening','journal'} else 2,x[1].detail['due_at']))
    queued=0
    for n in range(0,len(candidates),3):
        group=candidates[n:n+3];ids=[v.run_id for _,v in group]
        text='\n\n'.join(prompt(db,s,r) or '' for r,_ in group)
        job=queue_projection(db,event_id=None,user_id=s.user_id,target='telegram',job_type='accountability_notice',payload={'chat_id':s.telegram_allowed_user_id,'routine_notification':True,'accountability_slots':ids,'reply_ciphertext':base64.b64encode(__import__('ahsan_os.services.conversation_history',fromlist=['encrypt_history']).encrypt_history(text.encode(),s)).decode(),'expires_at':max(v.detail['expires_at'] for _,v in group)},dedupe_key='accountability-envelope:'+canonical_hash(ids))
        for r,v in group:v.status='queued';v.detail={**v.detail,'job_id':job.job_id};r.status='awaiting_response'
        queued+=1
    db.flush();return queued

def preflight(db,s,job,now=None):
    """Owner lock serializes completion, global day budget, and transport claim."""
    now=ensure_aware(now or utc_now()).astimezone(ZONE);lock_owner(db,s.user_id);resolve_workflows(db,s,now);p,version=policy(db,s)
    valid=[]
    for identity in job.payload['accountability_slots']:
        a=db.get(JobRun,identity);r=workflow(db,s,a.detail['workflow_id']) if a else None
        if not a or a.detail['owner']!=s.user_id:raise ValueError('Notification slot owner mismatch')
        if a.status in {'sent','delivery_unknown','suppressed','expired'}:continue
        if a.detail['policy_revision']!=version or r.status in {'completed','dismissed','expired'} or complete(db,s,r) or datetime.fromisoformat(a.detail['expires_at'])<=now:
            a.status='suppressed';continue
        reason=suppression(db,s,now,r)
        if reason or r.detail.get('snoozed_until') and datetime.fromisoformat(r.detail['snoozed_until'])>now:
            a.status='deferred';continue
        if r.detail['kind']=='finance' and date.fromisoformat(r.detail['on']).weekday()!=6 and not nonempty_finance(db,s,date.fromisoformat(r.detail['on'])):a.status='suppressed';continue
        valid.append((r,a))
    if not valid:
        return 'defer' if any(db.get(JobRun,i).status=='deferred' for i in job.payload['accountability_slots']) else 'suppress'
    initial=any(a.detail['slot']==0 and r.detail['kind'] in {'morning','evening','journal'} for r,a in valid)
    if not reserve_envelope(db,s,job,now,initial):
        for r,a in valid:a.status='suppressed';a.detail={**a.detail,'reason':'daily_limit'}
        return 'suppress'
    attempt_id=str(uuid.uuid5(uuid.NAMESPACE_URL,f'accountability-attempt:{job.job_id}:{job.attempts}'))
    if not db.get(JobRun,attempt_id):db.add(JobRun(run_id=attempt_id,job_name='accountability_attempt',status='delivery_attempted',detail={'owner':s.user_id,'job_id':job.job_id,'attempt':job.attempts,'at':now.isoformat()}))
    buttons=[];texts=[]
    for r,a in valid:
        texts.append(prompt(db,s,r,now));token=a.detail['callback_token']
        buttons.append([{'text':r.detail['kind']+': Snooze 60m','callback_data':'an:s:'+token},{'text':'Dismiss','callback_data':'an:d:'+token}]);a.status='delivery_attempted'
    buttons.append([{'text':'Open ChatGPT','url':p.assistant_url}])
    from .conversation_history import encrypt_history
    job.payload={**job.payload,'reply_ciphertext':base64.b64encode(encrypt_history('\n\n'.join(texts).encode(),s)).decode(),'reply_markup':{'inline_keyboard':buttons},'active_accountability_slots':[a.run_id for _,a in valid]}
    return 'send'

def reserve_envelope(db,s,job,now,initial=False):
    """Shared cap for routine pushes; requested commitment/prayer controls stay separate."""
    lock_owner(db,s.user_id);p,_=policy(db,s)
    now=ensure_aware(now).astimezone(ZONE)
    # One reserved envelope per day; uncertain acceptance consumes its slot.
    day=now.date().isoformat();bud=str(uuid.uuid5(uuid.NAMESPACE_URL,f'accountability-budget:{s.user_id}:{day}'));budget=db.get(JobRun,bud)
    if not budget:budget=JobRun(run_id=bud,job_name='accountability_budget',status='active',detail={'owner':s.user_id,'jobs':[]});db.add(budget);db.flush()
    jobs=budget.detail['jobs']
    # Reserve today's still-future initial messages before spending follow-up capacity.
    reserved=sum(1 for k,t,e in windows(db,s,now.date(),p) if k in {'morning','evening','journal'} and t[0]>now)
    if job.job_id not in jobs and len(jobs)>=p.daily_limit-(0 if initial else reserved):
        return False
    if job.job_id not in jobs:budget.detail={**budget.detail,'jobs':[*jobs,job.job_id]}
    return True
def delivered(db,s,job,state,now=None):
    now=now or utc_now()
    attempt=db.get(JobRun,str(uuid.uuid5(uuid.NAMESPACE_URL,f'accountability-attempt:{job.job_id}:{job.attempts}')))
    if attempt:attempt.status=state;attempt.finished_at=now
    for identity in job.payload.get('active_accountability_slots',[]):
        a=db.get(JobRun,identity);a.status=state;a.detail={**a.detail,'transport_state':state,'attempts':job.attempts,'at':now.isoformat()}
        r=workflow(db,s,a.detail['workflow_id'])
        if r.detail['kind']=='finance' and state in {'sent','delivery_unknown'}:
            for currency in finance_context(db,s,date.fromisoformat(r.detail['on']))['low_funds_pending_alert']:
                key='low-funds:'+currency;store(db,s,'low_funds_episode',key,{'state':'alerted'},keyed(db,s,key))
    # Deferred sections were not delivered with the aggregate; return their own
    # slot to scheduling, without replaying sections already accepted/uncertain.
    for identity in job.payload['accountability_slots']:
        a=db.get(JobRun,identity)
        if a.status=='deferred':a.status='scheduled'
def read(db,s,name,args):
    require(db,s,'read_records')
    if name=='checkin_context':
        if set(args)-{'kind','on'} or args.get('kind') not in KINDS:raise ValueError('Exact kind and date required')
        return context(db,s,args['kind'],args['on'])
    if name=='finance_questions':
        if set(args)-{'on','currency'}:raise ValueError('Unexpected financial query')
        return finance_context(db,s,date.fromisoformat(args.get('on') or str(utc_now().astimezone(ZONE).date())),args.get('currency','PKR'))
    if set(args)-{'on','workflow_id'}:raise ValueError('Unexpected notification query')
    p,version=policy(db,s);rows=[workflow(db,s,args['workflow_id'])] if args.get('workflow_id') else list(db.scalars(select(JobRun).where(JobRun.job_name=='accountability_workflow',JobRun.detail['owner'].as_string()==s.user_id).order_by(JobRun.started_at.desc()).limit(60)))
    ids={r.run_id for r in rows if not args.get('on') or r.detail['on']==args['on']}
    slots=list(db.scalars(select(JobRun).where(JobRun.job_name=='accountability_slot',JobRun.detail['owner'].as_string()==s.user_id).order_by(JobRun.started_at.desc()).limit(300)))
    return {'enabled':enabled(s),'channel':s.notification_channel,'policy_revision':version,'policy':p.model_dump(mode='json'),'workflows':[{'workflow_id':r.run_id,'state':r.status,**r.detail} for r in rows if r.run_id in ids],'slots':[{'slot_id':r.run_id,'state':r.status,**{k:v for k,v in r.detail.items() if k!='callback_token'}} for r in slots if r.detail['workflow_id'] in ids],'notice':'Delivery is not user completion. No background model calls or ChatGPT message injection.'}
def callback(db,s,update):
    cb=update.get('callback_query')
    if not isinstance(cb,dict) or type(update.get('update_id')) is not int:return None
    if update['update_id']<0 or not isinstance(cb.get('id'),str) or not 1<=len(cb['id'])<=256:return None
    data=cb.get('data','')
    if not isinstance(data,str):return None
    if not re.fullmatch(r'an:[sd]:[a-f0-9]{32}',data):return None
    sender=(cb.get('from') or {}).get('id');msg=cb.get('message') or {};chat=msg.get('chat') or {}
    if s.telegram_allowed_user_id is None or sender!=s.telegram_allowed_user_id or chat.get('id')!=sender or chat.get('type')!='private':raise ValueError('Callback owner mismatch')
    lock_owner(db,s.user_id);key='notification-callback:'+str(update['update_id']);old=keyed(db,s,key)
    if old:return body(old,s)
    require(db,s,'routine_outreach')
    a=db.scalar(select(JobRun).where(JobRun.job_name=='accountability_slot',JobRun.detail['owner'].as_string()==s.user_id,JobRun.detail['callback_token'].as_string()==data[5:]))
    if not a:raise ValueError('Notification callback unavailable')
    if a.detail['policy_revision']!=policy(db,s)[1]:raise ValueError('Notification policy changed; retrieve current workflow')
    job=db.get(ProjectionOutbox,a.detail.get('job_id'))
    if not job or msg.get('message_id') not in job.payload.get('message_ids',[]):raise ValueError('Callback must reference the delivered message')
    if update.get('transport')=='discord' and (job.payload.get('delivery_channel')!='discord' or job.payload.get('discord_dm_channel_id')!=s.discord_dm_channel_id):
        raise ValueError('Discord callback delivery binding mismatch')
    r=workflow(db,s,a.detail['workflow_id'])
    result=control(db,s,{'workflow_id':r.run_id,'expected_revision':r.detail['revision'],'action':'snooze' if data[3]=='s' else 'dismiss','minutes':60})
    store(db,s,'notification_callback',key,result)
    queue_projection(db,event_id=None,user_id=s.user_id,target='telegram',job_type='notification_callback_ack',payload={'chat_id':sender,'callback_query_id':cb['id'],'reply_ciphertext':base64.b64encode(__import__('ahsan_os.services.conversation_history',fromlist=['encrypt_history']).encrypt_history(result['state'].encode(),s)).decode()},dedupe_key=key)
    return result
