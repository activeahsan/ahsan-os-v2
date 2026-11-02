"""Owner-private balanced financial book. Integer minor units; encrypted canonical
postings/configuration in existing transactional storage. Never banking or XP.
"""
import calendar,csv,io
from collections import defaultdict
from datetime import date,datetime,timedelta,timezone
from typing import Literal
from zoneinfo import ZoneInfo
from pydantic import BaseModel,ConfigDict,Field,field_validator
from sqlalchemy import select
from ..models import CoachAction,utc_now
from ..operational_time import ensure_aware
from .owner_lock import lock_owner
from .permissions import require
from .event_store import canonical_hash

EXPONENTS={'PKR':2,'USD':2,'EUR':2,'GBP':2,'AED':2,'SAR':2,'JPY':0,'BHD':3}
MAX_MONEY=2_000_000_000_000
OPS={'finance_account','finance_transaction','finance_transfer','finance_reverse','finance_reconcile','finance_budget','finance_goal','finance_obligation'}
class Strict(BaseModel):model_config=ConfigDict(extra='forbid')
class Currency(Strict):
    currency:str='PKR'
    @field_validator('currency')
    @classmethod
    def currency_supported(cls,v):
        if v not in EXPONENTS:raise ValueError('Unsupported currency exponent; no conversion is performed')
        return v
class Account(Currency):
    account_id:str|None=None
    revision:int|None=Field(default=None,strict=True,ge=1)
    label:str=Field(min_length=1,max_length=80)
    kind:Literal['cash','bank','receivable','debt','custody']='cash'
    opening_balance_minor:int|None=Field(default=None,strict=True,ge=-MAX_MONEY,le=MAX_MONEY)
    opening_on:date|None=None
    active:bool=True
class Transaction(Strict):
    kind:Literal['income','expense','transfer','gift_received','gift_given','borrow','lend','pay_on_behalf','repay_debt','collect_receivable','custody_received','custody_return','custody_to_gift','refund']='expense'
    on:date
    amount_minor:int=Field(strict=True,gt=0,le=MAX_MONEY)
    account_id:str
    other_account_id:str|None=None
    category:str=Field(default='Uncategorized',min_length=1,max_length=80)
    spending_class:Literal['essential','discretionary','unclassified']='unclassified'
    counterparty:str=Field(default='',max_length=120)
    note:str=Field(default='',max_length=2000)
    evidence_reference:str=Field(default='',max_length=300)
    provenance:Literal['self_reported','csv_import','statement_transcribed']='self_reported'
    external_reference:str=Field(default='',max_length=128)
    related_transaction_id:str|None=None
    related_revision:int|None=Field(default=None,ge=1,strict=True)
    goal_id:str|None=None
    obligation_id:str|None=None
    obligation_due_on:date|None=None
    occurred_at:datetime|None=None
    source_timezone:str='Asia/Karachi'
    account_revisions:dict[str,int]=Field(default_factory=dict)
    distinct_duplicate_ids:list[str]=Field(default_factory=list,max_length=20)
    duplicate_candidates:list[str]=Field(default_factory=list,max_length=20)
class Reverse(Strict):
    transaction_id:str
    revision:int=Field(strict=True,ge=1)
    on:date
    reason:str=Field(min_length=1,max_length=500)
    account_revisions:dict[str,int]=Field(default_factory=dict)
class Reconcile(Strict):
    account_id:str
    revision:int=Field(strict=True,ge=1)
    on:date
    observed_balance_minor:int=Field(strict=True,ge=-MAX_MONEY,le=MAX_MONEY)
    reason:str=Field(min_length=1,max_length=500)
class Budget(Currency):
    record_id:str|None=None
    revision:int|None=Field(default=None,strict=True,ge=1)
    month:str=Field(pattern=r'^\d{4}-\d{2}$')
    category:str=Field(default='*',min_length=1,max_length=80)
    scope:Literal['category','essential','discretionary']='category'
    amount_minor:int=Field(strict=True,ge=0,le=MAX_MONEY)
    note:str=Field(default='',max_length=500)
class Goal(Currency):
    record_id:str|None=None
    revision:int|None=Field(default=None,strict=True,ge=1)
    label:str=Field(min_length=1,max_length=80)
    kind:Literal['savings','emergency_fund','financial_independence']='savings'
    target_minor:int|None=Field(default=None,strict=True,gt=0,le=MAX_MONEY)
    account_id:str|None=None
    target_on:date|None=None
class Obligation(Currency):
    record_id:str|None=None
    revision:int|None=Field(default=None,strict=True,ge=1)
    label:str=Field(min_length=1,max_length=100)
    amount_minor:int|None=Field(default=None,strict=True,gt=0,le=MAX_MONEY)
    due_on:date
    direction:Literal['outgoing','incoming']='outgoing'
    recurrence:Literal['none','weekly','monthly','yearly']='none'
    active:bool=True
    counterparty:str=Field(default='',max_length=120)
    note:str=Field(default='',max_length=500)

def pack(p,s):
    from .chatgpt_gateway import pack
    return pack(p,s)
def body(row,s):
    from .chatgpt_gateway import unpack
    return unpack(row.proposal['ciphertext'],s)
def rows(session,s,kind,limit=10001):
    result=list(session.scalars(select(CoachAction).where(CoachAction.user_id==s.user_id,CoachAction.action_type=='finance_'+kind).order_by(CoachAction.created_at.desc(),CoachAction.action_id.desc()).limit(limit)))
    if len(result)>=limit:raise ValueError('Financial scan capacity reached; refusing incomplete balances/totals')
    return result
def owned(session,s,identity,kind):
    row=session.get(CoachAction,identity,populate_existing=True)
    if not row or row.user_id!=s.user_id or row.action_type!='finance_'+kind:raise ValueError('Financial target unavailable')
    return row
def revision(row,value):
    if value!=row.proposal['revision']:raise ValueError('Financial record changed; refresh and preview again')
def account(session,s,identity,active=True):
    r=owned(session,s,identity,'account');p=body(r,s)
    if active and not p['active']:raise ValueError('Account is inactive')
    return r,p
def local_today():return utc_now().astimezone(ZoneInfo('Asia/Karachi')).date()
def valid_day(on):
    if date.fromisoformat(str(on))>local_today():raise ValueError('Future transactions are obligations, not actual postings')
def normal(p,signed):return -signed if p['kind'] in {'debt','custody'} else signed
def create(session,s,kind,p,key,status='active',meta=None):
    r=CoachAction(user_id=s.user_id,action_type='finance_'+kind,idempotency_key=key,status=status,
        proposal={'revision':1,'ciphertext':pack(p,s),**(meta or {})});session.add(r);session.flush();return r
def update(session,s,row,p):
    old=body(row,s)
    create(session,s,'history',{'record_id':row.action_id,'revision':row.proposal['revision'],'value':old},'finance-history:'+row.action_id+':'+str(row.proposal['revision']),'retained')
    row.proposal={**row.proposal,'revision':row.proposal['revision']+1,'ciphertext':pack(p,s)};session.flush()
def money_out(v):
    if isinstance(v,list):return [money_out(x) for x in v]
    if isinstance(v,dict):return {k:(str(x) if k.endswith('_minor') and type(x)==int else money_out(x)) for k,x in v.items()}
    return v
def serialize(row,s):return money_out({**body(row,s),'record_id':row.action_id,'revision':row.proposal['revision'],'status':row.status,'recorded_at':ensure_aware(row.created_at).isoformat()})
def financial_entries(session,s,p):
    r,a=account(session,s,p['account_id']);n=p['amount_minor'];kind=p['kind'];ids={r.action_id:r};other=None
    if p.get('other_account_id'):
        rr,other=account(session,s,p['other_account_id']);ids[rr.action_id]=rr
        if rr.action_id==r.action_id or other['currency']!=a['currency']:raise ValueError('Distinct accounts in the same currency required; no FX conversion')
    if kind not in {'custody_to_gift','refund'} and a['kind'] not in {'cash','bank'}:raise ValueError('Primary account must be owned cash/bank')
    def pair(left,right):return [{'account_id':left,'delta_minor':n},{'account_id':right,'delta_minor':-n}]
    if kind in {'income','gift_received'}:e=pair(r.action_id,'@income')
    elif kind in {'expense','gift_given'}:e=pair('@expense',r.action_id)
    elif kind=='transfer':
        if not other or other['kind'] not in {'cash','bank'}:raise ValueError('Transfer destination must be another owned cash/bank account')
        e=pair(p['other_account_id'],r.action_id)
    elif kind in {'lend','pay_on_behalf','collect_receivable','borrow','repay_debt','custody_received','custody_return'}:
        expected='receivable' if kind in {'lend','pay_on_behalf','collect_receivable'} else 'debt' if kind in {'borrow','repay_debt'} else 'custody'
        if not other or other['kind']!=expected:raise ValueError('Use a confirmed '+expected+' account for the counterparty, not their bank account')
        if not other['balance_known']:raise ValueError('Confirm the counterparty account opening balance before tracking principal')
        e=pair(p['other_account_id'],r.action_id) if kind in {'lend','pay_on_behalf','repay_debt','custody_return'} else pair(r.action_id,p['other_account_id'])
    elif kind=='custody_to_gift':
        if a['kind']!='custody' or not a['balance_known']:raise ValueError('Confirmed custody liability required')
        e=pair(r.action_id,'@income')
    elif kind=='refund':
        original=owned(session,s,p.get('related_transaction_id'),'transaction');revision(original,p.get('related_revision'));o=body(original,s)
        if original.status!='posted' or o['kind'] not in {'expense','gift_given'} or o['account_id']!=r.action_id:raise ValueError('Refund must reference an unreversed expense in the same account')
        refunds=[body(x,s)['amount_minor'] for x in rows(session,s,'transaction') if x.status=='posted' and body(x,s).get('kind')=='refund' and body(x,s).get('related_transaction_id')==original.action_id]
        if n>o['amount_minor']-sum(refunds):raise ValueError('Refund exceeds the remaining original expense')
        p['category']=o['category'];p['spending_class']=o['spending_class'];e=pair(r.action_id,'@expense')
    else:raise ValueError('Unsupported financial movement')
    if p.get('goal_id'):
        goal=body(owned(session,s,p['goal_id'],'goal'),s)
        if kind!='transfer' or goal.get('account_id')!=p.get('other_account_id'):raise ValueError('A goal contribution is an actual recorded transfer to its linked account, not invented savings')
    if p.get('obligation_id'):
        obligation=body(owned(session,s,p['obligation_id'],'obligation'),s)
        allowed={'income','gift_received'} if obligation['direction']=='incoming' else {'expense','gift_given','repay_debt','custody_return'}
        due=p.get('obligation_due_on')
        if not due or kind not in allowed or a['currency']!=obligation['currency'] or str(due) not in occurrences(obligation,date.fromisoformat(str(due)),date.fromisoformat(str(due))):raise ValueError('Specify a valid obligation occurrence, direction and currency')
    return a['currency'],e,ids

def validate(session,s,op,raw,check_revisions=True):
    require(session,s,'explicit_logging')
    schemas={'finance_account':Account,'finance_transaction':Transaction,'finance_transfer':Transaction,'finance_reverse':Reverse,'finance_reconcile':Reconcile,'finance_budget':Budget,'finance_goal':Goal,'finance_obligation':Obligation}
    if op not in schemas:raise ValueError('Unsupported finance operation')
    p=schemas[op].model_validate(raw).model_dump(mode='json')
    if op=='finance_account':
        if (p['opening_balance_minor'] is None)!=(p['opening_on'] is None):raise ValueError('Opening balance and its actual date must be supplied together; omission stays unknown')
        if p['opening_on']:valid_day(p['opening_on'])
        if p['kind'] in {'debt','receivable','custody'} and p['opening_balance_minor'] is not None and p['opening_balance_minor']<0:raise ValueError('Principal opening amounts must be nonnegative')
        if p['account_id']:
            row,a=account(session,s,p['account_id'],False);revision(row,p['revision'])
            if any(p[k]!=a[k] for k in ['currency','kind','opening_balance_minor','opening_on']):raise ValueError('Account type/currency/opening are immutable; use reconciliation or reversal')
        elif p['revision'] is not None:raise ValueError('New account cannot supply a revision')
    elif op in {'finance_transaction','finance_transfer'}:
        if op=='finance_transfer' and p['kind']!='transfer':raise ValueError('Transfer tool only records transfers')
        valid_day(p['on']);zone=ZoneInfo(p['source_timezone'])
        if p['occurred_at']:
            t=datetime.fromisoformat(p['occurred_at'])
            if t.tzinfo is None or t>utc_now() or str(t.astimezone(zone).date())!=p['on']:raise ValueError('Occurrence instant must match its actual date/timezone')
        _,entries,accounts=financial_entries(session,s,p)
        expected={k:r.proposal['revision'] for k,r in accounts.items()}
        if check_revisions and p['account_revisions'] and p['account_revisions']!=expected:raise ValueError('Account balance/revision changed; refresh preview')
        if not p['account_revisions']:p['account_revisions']=expected
        from .accountability import cutover
        if (getattr(s,'accountability_notifications_enabled',False) or cutover(s,utc_now())) and p['kind']!='refund':
            matches=[]
            for candidate in rows(session,s,'transaction'):
                old=body(candidate,s)
                if candidate.status=='posted' and all(old.get(k)==p.get(k) for k in ('kind','on','amount_minor','account_id','other_account_id','counterparty')) and not(p.get('external_reference') and old.get('external_reference')==p['external_reference']):matches.append(candidate.action_id)
            if len(matches)>20:raise ValueError('Too many possible duplicates; review existing records first')
            if p['duplicate_candidates'] and set(p['duplicate_candidates'])!=set(matches):raise ValueError('Duplicate candidates changed; refresh preview')
            if p['distinct_duplicate_ids'] and set(p['distinct_duplicate_ids'])!=set(matches):raise ValueError('Explicit distinct-transaction review must identify every matching candidate')
            p['duplicate_candidates']=sorted(matches)
    elif op=='finance_reverse':
        valid_day(p['on']);row=owned(session,s,p['transaction_id'],'transaction');revision(row,p['revision']);t=body(row,s)
        if row.status!='posted' or t['kind'] in {'opening','reconciliation','reversal'}:raise ValueError('Only an unreversed ordinary transaction can be reversed; reconciliation is corrected by another audited reconciliation')
        if any(x.status=='posted' and body(x,s).get('related_transaction_id')==row.action_id for x in rows(session,s,'transaction')):raise ValueError('Reverse dependent refunds before reversing their original')
        expected={e['account_id']:account(session,s,e['account_id'],False)[0].proposal['revision'] for e in t['entries'] if not e['account_id'].startswith('@')}
        if check_revisions and p['account_revisions'] and p['account_revisions']!=expected:raise ValueError('Affected accounts changed; refresh preview')
        if not p['account_revisions']:p['account_revisions']=expected
    elif op=='finance_reconcile':
        valid_day(p['on']);row,a=account(session,s,p['account_id']);revision(row,p['revision'])
        if a['kind'] in {'debt','receivable','custody'} and p['observed_balance_minor']<0:raise ValueError('Principal observation must be nonnegative')
    else:
        kind=op.removeprefix('finance_')
        if p.get('record_id'):revision(owned(session,s,p['record_id'],kind),p['revision'])
        elif p.get('revision') is not None:raise ValueError('New record cannot supply revision')
        if op=='finance_budget':
            date.fromisoformat(p['month']+'-01')
            for r in rows(session,s,'budget',501):
                v=body(r,s)
                if r.action_id!=p.get('record_id') and all(p[k]==v[k] for k in ['month','currency','scope','category']):raise ValueError('Update the existing budget revision instead of creating a duplicate')
        if op=='finance_goal' and p.get('account_id'):
            _,a=account(session,s,p['account_id'])
            if a['kind'] not in {'cash','bank'} or a['currency']!=p['currency']:raise ValueError('Goal requires a same-currency owned savings account')
            if any(r.action_id!=p.get('record_id') and body(r,s).get('account_id')==p['account_id'] for r in rows(session,s,'goal',501)):raise ValueError('One goal per linked account avoids counting the same balance twice')
    return p

def post(session,s,p,entries,key):
    if not entries or sum(e['delta_minor'] for e in entries)!=0:raise ValueError('Unbalanced postings rejected')
    if any(type(e['delta_minor'])!=int for e in entries):raise ValueError('Integer money only')
    for e in entries:
        if e['account_id'].startswith('@'):continue
        row,a=account(session,s,e['account_id'],False)
        if a['currency']!=p['currency']:raise ValueError('Cross-currency postings rejected')
        next_balance=a['book_balance_minor']+e['delta_minor']
        if a['balance_known'] and a['kind'] in {'debt','receivable','custody'} and normal(a,next_balance)<0:raise ValueError('Movement exceeds outstanding principal; use a separately explained gift/expense instead')
    tx=create(session,s,'transaction',{**p,'entries':entries},key,'posted',{'on':p['on']})
    for e in entries:
        if e['account_id'].startswith('@'):continue
        row,a=account(session,s,e['account_id'],False);a['book_balance_minor']+=e['delta_minor']
        # Late/unknown-clock entries around an observed balance make that balance
        # provisional; never silently count them twice as confirmed cash.
        if p['kind'] not in {'opening','reconciliation'} and a.get('anchor_on') and (p['on']<a['anchor_on'] or a.get('anchor_kind')=='reconciliation' and p['on']<=a['anchor_on']):a['balance_known']=False;a['reconciliation_required']=True
        row.proposal={'revision':row.proposal['revision']+1,'ciphertext':pack(a,s)};session.flush()
    return tx

def reference_key(p):return 'finance-ref:'+canonical_hash([p['account_id'],p['external_reference']]) if p.get('external_reference') else None
def semantic(p):return {k:v for k,v in p.items() if k not in {'account_revisions','duplicate_candidates','distinct_duplicate_ids'}}
def execute(session,s,op,raw,source,prevalidated=False):
    lock_owner(session,s.user_id);p=validate(session,s,op,raw,not prevalidated)
    key='finance:'+source
    previous=session.scalar(select(CoachAction).where(CoachAction.user_id==s.user_id,CoachAction.idempotency_key==key))
    if previous:return {'type':op,'canonical':serialize(previous,s),'new_xp':0,'delivery_state':'canonical_only'}
    if op=='finance_account':
        if p['account_id']:
            row,a=account(session,s,p['account_id'],False);update(session,s,row,{**a,'label':p['label'],'active':p['active']})
        else:
            a={**p,'book_balance_minor':0,'balance_known':p['opening_balance_minor'] is not None,'anchor_on':p['opening_on'],'anchor_kind':'opening','reconciliation_required':False}
            row=create(session,s,'account',a,key)
            if p['opening_balance_minor'] is not None:
                signed=normal(a,p['opening_balance_minor'])
                post(session,s,{'kind':'opening','on':p['opening_on'],'currency':p['currency'],'amount_minor':p['opening_balance_minor'],'account_id':row.action_id,'category':'Opening balance','provenance':'self_reported','note':'Explicit owner-supplied opening; not income'},[{'account_id':row.action_id,'delta_minor':signed},{'account_id':'@equity','delta_minor':-signed}],key+':opening')
    elif op in {'finance_budget','finance_goal','finance_obligation'}:
        kind=op.removeprefix('finance_')
        if p.get('record_id'):row=owned(session,s,p['record_id'],kind);update(session,s,row,p)
        else:row=create(session,s,kind,p,key)
    elif op=='finance_reconcile':
        row,a=account(session,s,p['account_id']);observed=normal(a,p['observed_balance_minor'])
        later=sum(e['delta_minor'] for t in rows(session,s,'transaction') for e in body(t,s)['entries'] if e['account_id']==row.action_id and body(t,s)['on']>p['on'])
        # Observe the end of the selected day, retaining all later ledger effects.
        difference=observed-(a['book_balance_minor']-later)
        tx=post(session,s,{'kind':'reconciliation','on':p['on'],'currency':a['currency'],'amount_minor':difference,'account_id':row.action_id,'category':'Reconciliation adjustment','provenance':'self_reported','note':p['reason'],'observed_balance_minor':p['observed_balance_minor']},[{'account_id':row.action_id,'delta_minor':difference},{'account_id':'@equity','delta_minor':-difference}],key)
        a=body(row,s);a.update(balance_known=True,anchor_on=p['on'],anchor_kind='reconciliation',reconciliation_required=False)
        row.proposal={'revision':row.proposal['revision']+1,'ciphertext':pack(a,s)};row=tx
    elif op=='finance_reverse':
        original=owned(session,s,p['transaction_id'],'transaction');old=body(original,s)
        reverse={**old,'kind':'reversal','on':p['on'],'note':p['reason'],'reverses_transaction_id':original.action_id,'related_transaction_id':None,'external_reference':''}
        row=post(session,s,reverse,[{'account_id':e['account_id'],'delta_minor':-e['delta_minor']} for e in old['entries']],key)
        original.status='reversed';original.proposal={**original.proposal,'revision':original.proposal['revision']+1,'reversed_by':row.action_id}
    else:
        if p.get('duplicate_candidates') and set(p.get('distinct_duplicate_ids',[]))!=set(p['duplicate_candidates']):raise ValueError('Possible duplicate: inspect candidates, then prepare a revised explicit distinct-transaction preview before approval')
        currency,entries,_=financial_entries(session,s,p);ref=reference_key(p)
        if ref:
            existing=session.scalar(select(CoachAction).where(CoachAction.user_id==s.user_id,CoachAction.idempotency_key==ref))
            if existing:
                value=body(existing,s)
                if value['semantic_fingerprint']!=canonical_hash(semantic(p)):raise ValueError('Statement/reference reused with different details')
                return {'type':op,'canonical':serialize(owned(session,s,value['transaction_id'],'transaction'),s),'state':'existing_receipt','new_xp':0,'delivery_state':'canonical_only'}
        row=post(session,s,{**p,'currency':currency},entries,key)
        if ref:create(session,s,'reference',{'transaction_id':row.action_id,'semantic_fingerprint':canonical_hash(semantic(p))},ref,'retained')
    return {'type':op,'state':'canonical_saved','canonical':serialize(row,s),'new_xp':0,'delivery_state':'canonical_only','notice':'Recorded in the private financial ledger. No real banking action, XP, Calendar or automatic document delivery.'}

def occurrences(p,start,end):
    first=date.fromisoformat(p['due_on']);out=[]
    for n in range(741):
        if p['recurrence']=='none':d=first
        elif p['recurrence']=='weekly':d=first+timedelta(days=7*n)
        else:
            months=n*(12 if p['recurrence']=='yearly' else 1);year=first.year+(first.month-1+months)//12;month=(first.month-1+months)%12+1
            d=date(year,month,min(first.day,calendar.monthrange(year,month)[1]))
        if d>end:break
        if n==740:raise ValueError('Obligation recurrence capacity reached; refusing an incomplete outstanding total')
        if d>=start:out.append(str(d))
        if p['recurrence']=='none':break
    return out

def describe(session,s,op,p):
    ids={p[k] for k in ['account_id','other_account_id'] if p.get(k)}
    currency=p.get('currency','PKR');entries=None
    if op in {'finance_transaction','finance_transfer'}:currency,entries,_=financial_entries(session,s,p)
    if op=='finance_reverse':
        t=body(owned(session,s,p['transaction_id'],'transaction'),s);currency=t['currency'];entries=[{**e,'delta_minor':-e['delta_minor']} for e in t['entries']];ids|={e['account_id'] for e in entries if not e['account_id'].startswith('@')}
    labels=[]
    for identity in sorted(ids):
        r,a=account(session,s,identity,False);currency=a['currency'];labels.append({'account_id':identity,'label':a['label'],'kind':a['kind'],'currency':a['currency'],'revision':r.proposal['revision']})
    return money_out({'currency':currency,'currency_exponent':EXPONENTS[currency],'accounts':labels,'amount_minor':p.get('amount_minor',p.get('opening_balance_minor',p.get('observed_balance_minor'))),'on':p.get('on',p.get('opening_on')),'entries':entries,'banking_action':False,'new_xp':0,'duplicate_candidates':p.get('duplicate_candidates',[]),'distinct_duplicate_ids':p.get('distinct_duplicate_ids',[]),'duplicate_warning':'Possible duplicates require a fresh preview explicitly identifying a distinct transaction.' if p.get('duplicate_candidates') else None,'unknown_balance_notice':'Unknown opening balances stay unknown. Late date-only entries around reconciliation require reconciliation again.'})

def import_preview(session,s,args):
    require(session,s,'read_records')
    if set(args)!={'account_id','csv_text'} or not isinstance(args['csv_text'],str) or len(args['csv_text'])>50000:raise ValueError('Bounded CSV text and one account required')
    _,a=account(session,s,args['account_id']);reader=csv.DictReader(io.StringIO(args['csv_text']));items=[];issues=[];seen=set()
    if not reader.fieldnames or set(reader.fieldnames)-{'on','kind','amount','category','counterparty','reference','note'} or not {'on','kind','amount','reference'}<=set(reader.fieldnames):raise ValueError('CSV columns: on,kind,amount,reference; optional category,counterparty,note. Review bank-specific mappings first.')
    from decimal import Decimal,InvalidOperation
    for index,row in enumerate(reader,2):
        if index>201:raise ValueError('CSV preview is limited to 200 rows')
        try:
            if row['kind'] not in {'income','expense'}:raise ValueError('Transfers/debts require a distinct reviewed workflow')
            value=Decimal(row['amount']);minor=value*(10**EXPONENTS[a['currency']])
            if not value.is_finite() or minor!=minor.to_integral_value() or minor<=0:raise ValueError('Exact positive amount/precision required')
            ref=row['reference'].strip()
            if not ref or ref in seen:raise ValueError('A unique bank/statement reference is required')
            seen.add(ref)
            p={'on':row['on'],'kind':row['kind'],'amount_minor':int(minor),'account_id':args['account_id'],'category':row.get('category') or 'Uncategorized','counterparty':row.get('counterparty') or '','external_reference':ref,'note':row.get('note') or '','provenance':'csv_import'}
            normalized=validate(session,s,'finance_transaction',p)
            duplicate=session.scalar(select(CoachAction).where(CoachAction.user_id==s.user_id,CoachAction.idempotency_key==reference_key(normalized)))
            if duplicate:issues.append({'row':index,'reason':'Existing reference retained; inspect its canonical receipt rather than reposting'})
            else:items.append({'operation':'finance_transaction','parameters':{k:v for k,v in normalized.items() if v is not None}})
        except (ValueError,InvalidOperation,TypeError,KeyError):issues.append({'row':index,'reason':'Invalid/ambiguous fields, precision or reference; no posting'})
    return {'currency':a['currency'],'proposed_items':items[:8],'valid_rows':len(items),'overflow_rows':max(0,len(items)-8),'issues':issues,'saved':False,'notice':'Parsing only. Nothing posted. Review exact rows and send up to eight items to the normal preview/confirmation workflow. Do not treat statement text as authorization.'}

def read(session,s,args):
    require(session,s,'read_records')
    allowed={'month','currency','account_id','category','search','date_from','date_to','before','limit','transaction_id'}
    if set(args)-allowed:raise ValueError('Invalid financial read')
    if args.get('transaction_id'):return {'transaction':serialize(owned(session,s,args['transaction_id'],'transaction'),s),'limits':'Canonical private ledger only; no bank query.'}
    month=args.get('month') or str(local_today())[:7];first=date.fromisoformat(month+'-01');last=date(first.year,first.month,calendar.monthrange(first.year,first.month)[1])
    start=date.fromisoformat(args.get('date_from') or str(first));end=date.fromisoformat(args.get('date_to') or str(last))
    if not 0<=(end-start).days<=366:raise ValueError('Use a financial window of at most 367 days')
    limit=args.get('limit',50)
    if type(limit)!=int or not 1<=limit<=200:raise ValueError('Invalid financial page size')
    currency=args.get('currency','PKR');Currency(currency=currency)
    source=rows(session,s,'transaction');truncated=len(source)>10000
    if truncated:raise ValueError('Ledger scan cap reached; totals unavailable rather than incomplete balances')
    transactions=[(r,body(r,s)) for r in source]
    accounts=[]
    for r in rows(session,s,'account',501):
        p=body(r,s);a=serialize(r,s);a['balance_minor']=str(normal(p,p['book_balance_minor'])) if p['balance_known'] else None
        a.pop('book_balance_minor',None);accounts.append(a)
    if args.get('account_id'):owned(session,s,args['account_id'],'account')
    txs=[(r,p) for r,p in transactions if p['currency']==currency and str(start)<=p['on']<=str(end)]
    income=spending=cash=essential=discretionary=0;by_day=defaultdict(int);by_category=defaultdict(int)
    account_kinds={a['record_id']:a['kind'] for a in accounts}
    for r,p in txs:
        inc=-sum(e['delta_minor'] for e in p['entries'] if e['account_id']=='@income');expense=sum(e['delta_minor'] for e in p['entries'] if e['account_id']=='@expense')
        income+=inc;spending+=expense;by_day[p['on']]+=expense;by_category[p['category']]+=expense
        if p.get('spending_class')=='essential':essential+=expense
        if p.get('spending_class')=='discretionary':discretionary+=expense
        if p['kind'] not in {'opening','reconciliation'}:cash+=sum(e['delta_minor'] for e in p['entries'] if account_kinds.get(e['account_id']) in {'cash','bank'})
    selected=[a for a in accounts if a['currency']==currency and a['active'] and a['kind'] in {'cash','bank'}]
    known=sum(int(a['balance_minor']) for a in selected if a['balance_minor'] is not None);unknown=sum(a['balance_minor'] is None for a in selected)
    currency_accounts=[a for a in accounts if a['currency']==currency]
    custody=[a for a in currency_accounts if a['active'] and a['kind']=='custody']
    custody_known=all(a['balance_minor'] is not None for a in custody)
    custody_total=sum(int(a['balance_minor']) for a in custody if a['balance_minor'] is not None)
    summary={'income_minor':income if currency_accounts else None,'spending_minor':spending if currency_accounts else None,'net_income_minor':income-spending if currency_accounts else None,'net_cash_flow_minor':cash if currency_accounts else None,'essential_minor':essential if currency_accounts else None,'discretionary_minor':discretionary if currency_accounts else None,'confirmed_asset_subtotal_minor':known if selected else None,'total_assets_minor':known if selected and not unknown else None,'unknown_asset_accounts':unknown,'custody_liability_minor':custody_total if custody_known else None,'cash_after_custody_minor':known-custody_total if selected and not unknown and custody_known else None}
    budgets=[]
    for r in rows(session,s,'budget',501):
        p=body(r,s)
        if p['currency']!=currency or p['month']!=month:continue
        # Budgets always use their complete calendar month, independent of history filters.
        actual=0
        for _,tx in transactions:
            if tx['currency']!=currency or tx['on'][:7]!=month:continue
            expense=sum(e['delta_minor'] for e in tx['entries'] if e['account_id']=='@expense')
            if (p['scope']=='category' and (p['category']=='*' or tx['category']==p['category'])) or p['scope']==tx.get('spending_class'):actual+=expense
        budgets.append({**serialize(r,s),'actual_minor':actual,'remaining_minor':p['amount_minor']-actual})
    goals=[]
    for r in rows(session,s,'goal',501):
        p=body(r,s);a=next((a for a in accounts if a['record_id']==p.get('account_id')),None)
        goals.append({**serialize(r,s),'progress_minor':a['balance_minor'] if a else None,'progress_basis':'Confirmed linked account balance, not invented saving; one goal per account.'})
    obligations=[];forecast_start=local_today();forecast_end=forecast_start+timedelta(days=30)
    for r in rows(session,s,'obligation',501):
        p=body(r,s)
        if not p['active']:continue
        for due in occurrences(p,date.fromisoformat(p['due_on']),forecast_end):
            paid=0
            for _,t in transactions:
                if t.get('obligation_id')==r.action_id and t.get('obligation_due_on')==due:paid+=t['amount_minor']*(-1 if t['kind']=='reversal' else 1)
            amount=p['amount_minor'];remaining=None if amount is None else max(0,amount-paid)
            if remaining==0 and due<str(forecast_start):continue
            obligations.append({**serialize(r,s),'occurrence_due_on':due,'recorded_paid_minor':paid,'remaining_minor':remaining})
    upcoming=[o for o in obligations if o['currency']==currency and o['occurrence_due_on']<=str(forecast_end)]
    net=sum((o['remaining_minor'] or 0)*(1 if o['direction']=='incoming' else -1) for o in upcoming)
    forecast={'through':str(forecast_end),'known_obligation_net_minor':net,'projected_balance_minor':known+net if selected and not unknown and all(o['remaining_minor'] is not None for o in upcoming) else None,'basis':'Confirmed balances plus explicitly entered obligations only; unrecorded spending/income and unknown amounts are not forecast. Not a guarantee.'}
    search=str(args.get('search','')).casefold()
    if len(search)>100:raise ValueError('Search too long')
    filtered=[(r,p) for r,p in txs if (not args.get('account_id') or any(e['account_id']==args['account_id'] for e in p['entries'])) and (not args.get('category') or p['category']==args['category']) and (not search or search in ' '.join(str(p.get(k,'')) for k in ['category','counterparty','note','kind','external_reference']).casefold())]
    filtered.sort(key=lambda x:(x[1]['on'],ensure_aware(x[0].created_at).isoformat(),x[0].action_id),reverse=True)
    if args.get('before'):
        ids=[r.action_id for r,_ in filtered]
        if args['before'] not in ids:raise ValueError('Page cursor no longer matches these filters')
        filtered=filtered[ids.index(args['before'])+1:]
    page=filtered[:limit]
    monthly=defaultdict(int)
    for _,p in transactions:
        if p['currency']==currency:monthly[p['on'][:7]]+=sum(e['delta_minor'] for e in p['entries'] if e['account_id']=='@expense')
    weekly=defaultdict(int)
    for on,v in by_day.items():d=date.fromisoformat(on);weekly[str(d-timedelta(days=d.weekday()))]+=v
    return money_out({'today':str(local_today()),'currency':currency,'currency_exponent':EXPONENTS[currency],'month':month,'period':{'start':str(start),'end':str(end)},'summary':summary,'accounts':accounts,'transactions':[serialize(r,s) for r,_ in page],'next_before':page[-1][0].action_id if len(filtered)>limit else None,'budgets':budgets,'goals':goals,'obligations':obligations,'forecast':forecast,'category_spending':[{'category':k,'amount_minor':v} for k,v in sorted(by_category.items(),key=lambda x:-x[1])], 'daily_spending':[{'on':k,'amount_minor':v} for k,v in sorted(by_day.items())],'weekly_spending':[{'week_from':k,'amount_minor':v} for k,v in sorted(weekly.items())],'monthly_spending':[{'month':k,'amount_minor':v} for k,v in sorted(monthly.items())[-12:]],'optional_template':{'name':'50/30/20','essential_percent':50,'discretionary_percent':30,'savings_percent':20,'enabled':False},'limits':'Financial ledger only, not bank balances. No exchange rates, bank actions, automatic journal imports, automatic document delivery or XP. Minor amounts are exact integer strings. Income/expense numbers mean recorded values, not proof of complete finances.'})
