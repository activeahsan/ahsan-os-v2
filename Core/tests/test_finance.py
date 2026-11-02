"""Finance: real gateway/services/storage, synthetic records, providers denied."""
import uuid
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import pytest
from sqlalchemy import select,func
from sqlalchemy.orm import Session
from fastapi.testclient import TestClient
from ahsan_os.models import CoachAction,Event,XPLedger,ProjectionOutbox,utc_now
from ahsan_os.services import finance as f,chatgpt_gateway as g
from test_conversational_notes import cloud
from test_postgres_repair import pg_engine

DAY='2026-10-19'
def preview(db,s,op,p,key=None):
    result=g.prepare(db,s,{'request_id':key or str(uuid.uuid4()),'items':[{'operation':op,'parameters':p}]});db.commit();return result
def approve(db,s,p):
    result=g.confirm(db,s,p['action_id'],p['fingerprint']);db.commit();return result
def change(db,s,op,p):return approve(db,s,preview(db,s,op,p))['result']['results'][0]['canonical']
def acct(db,s,label='Synthetic cash',kind='cash',opening=100000,currency='PKR'):
    p={'label':label,'kind':kind,'currency':currency}
    if opening is not None:p.update(opening_balance_minor=opening,opening_on='2026-10-01')
    return change(db,s,'finance_account',p)['record_id']
def tx(db,s,a,n=30000,kind='expense',**extra):
    return change(db,s,'finance_transfer' if kind=='transfer' else 'finance_transaction',{'account_id':a,'on':DAY,'kind':kind,'amount_minor':n,**extra})
def view(db,s,**args):return f.read(db,s,{'month':'2026-10',**args})
def bal(db,s,a):return next(x['balance_minor'] for x in view(db,s)['accounts'] if x['record_id']==a)
def integrity(db,s):
    journal=[f.body(r,s) for r in f.rows(db,s,'transaction')]
    assert all(sum(e['delta_minor'] for e in t['entries'])==0 for t in journal)
    for r in f.rows(db,s,'account'):
        assert f.body(r,s)['book_balance_minor']==sum(e['delta_minor'] for t in journal for e in t['entries'] if e['account_id']==r.action_id)
    for model in (Event,XPLedger,ProjectionOutbox):assert db.scalar(select(func.count()).select_from(model))==0

@pytest.mark.parametrize('value',[1.1,True,'300',0,-1,2000000000001])
def test_strict_money(session,cloud,value):
    a=acct(session,cloud)
    with pytest.raises(ValueError):preview(session,cloud,'finance_transaction',{'account_id':a,'on':DAY,'amount_minor':value})
    integrity(session,cloud)

def test_unknown_currency_precision_and_dates(session,cloud):
    a=acct(session,cloud,opening=None);assert bal(session,cloud,a) is None
    t=tx(session,cloud,a,101,occurred_at='2026-10-18T20:30:00Z')
    assert t['on']==DAY and t['amount_minor']=='101' and t['source_timezone']=='Asia/Karachi'
    assert t['recorded_at'][:10]!=t['on'] and bal(session,cloud,a) is None
    with pytest.raises(ValueError):tx(session,cloud,a,101,occurred_at='2026-10-19T20:30:00Z')
    usd=acct(session,cloud,label='Synthetic USD',currency='USD')
    with pytest.raises(ValueError):tx(session,cloud,a,100,'transfer',other_account_id=usd)
    with pytest.raises(ValueError):acct(session,cloud,currency='UNKNOWN')
    assert view(session,cloud,currency='JPY')['summary']['spending_minor'] is None
    integrity(session,cloud)

def test_transfers_income_expense_and_encryption(session,cloud):
    a=acct(session,cloud);b=acct(session,cloud,label='Synthetic bank',kind='bank',opening=0)
    tx(session,cloud,a,20000,'transfer',other_account_id=b)
    assert (bal(session,cloud,a),bal(session,cloud,b))==('80000','20000')
    assert view(session,cloud)['summary']['spending_minor']=='0'
    tx(session,cloud,a,20001,'income');tx(session,cloud,a,301,'expense',note='Synthetic confidential meal',category='Food')
    v=view(session,cloud);assert v['summary']['income_minor']=='20001' and v['summary']['spending_minor']=='301' and v['summary']['net_cash_flow_minor']=='19700'
    assert all('confidential meal' not in str(r.proposal) and 'Synthetic cash' not in str(r.proposal) for r in session.scalars(select(CoachAction)))
    integrity(session,cloud)

@pytest.mark.parametrize('kind,first,repay',[('debt','borrow','repay_debt'),('receivable','pay_on_behalf','collect_receivable')])
def test_partial_principal(session,cloud,kind,first,repay):
    a=acct(session,cloud);other=acct(session,cloud,label='Synthetic principal',kind=kind,opening=0)
    tx(session,cloud,a,50000,first,other_account_id=other);tx(session,cloud,a,20000,repay,other_account_id=other)
    assert bal(session,cloud,other)=='30000'
    with pytest.raises(ValueError):tx(session,cloud,a,30001,repay,other_account_id=other)
    session.rollback();assert bal(session,cloud,other)=='30000'
    assert view(session,cloud)['summary']['spending_minor']=='0';integrity(session,cloud)

def test_third_party_money_is_not_personal_expense(session,cloud):
    cash=acct(session,cloud);custody=acct(session,cloud,label='Synthetic entrusted money',kind='custody',opening=0)
    tx(session,cloud,cash,60000,'custody_received',other_account_id=custody)
    tx(session,cloud,cash,10000,'custody_return',other_account_id=custody)
    assert view(session,cloud)['summary']['income_minor']=='0'
    assert view(session,cloud)['summary']['custody_liability_minor']=='50000'
    tx(session,cloud,custody,50000,'custody_to_gift');tx(session,cloud,cash,20000,'gift_given')
    v=view(session,cloud);assert v['summary']['income_minor']=='50000' and v['summary']['spending_minor']=='20000' and bal(session,cloud,custody)=='0'
    integrity(session,cloud)

def test_refund_reversal_and_stale_revision(session,cloud):
    a=acct(session,cloud);expense=tx(session,cloud,a,1200,category='Food',spending_class='essential')
    refund=tx(session,cloud,a,500,'refund',related_transaction_id=expense['record_id'],related_revision=expense['revision'])
    assert view(session,cloud)['summary']['spending_minor']=='700'
    with pytest.raises(ValueError):tx(session,cloud,a,701,'refund',related_transaction_id=expense['record_id'],related_revision=expense['revision'])
    with pytest.raises(ValueError):change(session,cloud,'finance_reverse',{'transaction_id':expense['record_id'],'revision':1,'on':DAY,'reason':'Synthetic correction'})
    change(session,cloud,'finance_reverse',{'transaction_id':refund['record_id'],'revision':1,'on':DAY,'reason':'Synthetic refund correction'})
    change(session,cloud,'finance_reverse',{'transaction_id':expense['record_id'],'revision':1,'on':DAY,'reason':'Synthetic expense correction'})
    assert view(session,cloud)['summary']['spending_minor']=='0' and bal(session,cloud,a)=='100000'
    assert f.owned(session,cloud,expense['record_id'],'transaction').status=='reversed'
    integrity(session,cloud)

def test_historical_reconciliation_preserves_later_postings(session,cloud):
    a=acct(session,cloud);tx(session,cloud,a,10000)
    r=f.owned(session,cloud,a,'account')
    change(session,cloud,'finance_reconcile',{'account_id':a,'revision':r.proposal['revision'],'on':'2026-10-18','observed_balance_minor':120000,'reason':'Synthetic end-of-day statement'})
    assert bal(session,cloud,a)=='110000' and view(session,cloud)['summary']['income_minor']=='0'
    tx(session,cloud,a,100,**{'on':'2026-10-18'})
    assert bal(session,cloud,a) is None
    integrity(session,cloud)

def test_retry_reference_atomic_batch_and_revision_guards(session,cloud):
    a=acct(session,cloud)
    p=preview(session,cloud,'finance_transaction',{'account_id':a,'on':DAY,'amount_minor':1000,'external_reference':'synthetic-unique'})
    first=approve(session,cloud,p);assert approve(session,cloud,p)['result']==first['result']
    again=tx(session,cloud,a,1000,external_reference='synthetic-unique');assert again['record_id']==first['result']['results'][0]['canonical']['record_id']
    with pytest.raises(ValueError):tx(session,cloud,a,1001,external_reference='synthetic-unique')
    session.rollback()
    raw={'request_id':'synthetic-batch','items':[{'operation':'finance_transaction','parameters':{'on':DAY,'account_id':a,'amount_minor':n}} for n in (100,200)]}
    p=g.prepare(session,cloud,raw);session.commit();approve(session,cloud,p)
    assert bal(session,cloud,a)=='98700'
    stale=preview(session,cloud,'finance_transaction',{'on':DAY,'account_id':a,'amount_minor':100})
    tx(session,cloud,a,100)
    with pytest.raises(ValueError):approve(session,cloud,stale)
    integrity(session,cloud)

def test_batch_failure_leaves_all_unchanged(session,cloud):
    a=acct(session,cloud);debt=acct(session,cloud,label='Synthetic debt',kind='debt',opening=1000)
    p=g.prepare(session,cloud,{'request_id':'synthetic-atomic','items':[{'operation':'finance_transaction','parameters':{'on':DAY,'account_id':a,'other_account_id':debt,'kind':'repay_debt','amount_minor':700}} for _ in range(2)]});session.commit()
    with pytest.raises(ValueError):approve(session,cloud,p)
    session.rollback();assert bal(session,cloud,a)=='100000' and bal(session,cloud,debt)=='1000'
    assert g.receipt(session,cloud,p['action_id'])['state']=='proposed';integrity(session,cloud)

def test_budget_goals_obligations_csv(session,cloud):
    a=acct(session,cloud);savings=acct(session,cloud,label='Synthetic savings',kind='bank',opening=0)
    b=change(session,cloud,'finance_budget',{'month':'2026-10','category':'Food','amount_minor':1000})
    with pytest.raises(ValueError):change(session,cloud,'finance_budget',{'month':'2026-10','category':'Food','amount_minor':1000})
    goal=change(session,cloud,'finance_goal',{'label':'Synthetic reserve','account_id':savings,'target_minor':5000})
    tx(session,cloud,a,2000,'transfer',other_account_id=savings,goal_id=goal['record_id'])
    bill=change(session,cloud,'finance_obligation',{'label':'Synthetic bill','due_on':DAY,'amount_minor':1000})
    overdue=change(session,cloud,'finance_obligation',{'label':'Synthetic overdue','due_on':'2026-08-01','amount_minor':2000})
    tx(session,cloud,a,400,category='Food',obligation_id=bill['record_id'],obligation_due_on=DAY)
    v=view(session,cloud,search='unrelated')
    assert v['budgets'][0]['actual_minor']=='400' and v['goals'][0]['progress_minor']=='2000'
    assert next(o for o in v['obligations'] if o['record_id']==bill['record_id'])['remaining_minor']=='600'
    assert next(o for o in v['obligations'] if o['record_id']==overdue['record_id'])['remaining_minor']=='2000'
    assert f.occurrences({'due_on':'2026-01-31','recurrence':'monthly'},__import__('datetime').date(2026,2,1),__import__('datetime').date(2026,3,31))==['2026-02-28','2026-03-31']
    count=len(f.rows(session,cloud,'transaction'))
    parsed=f.import_preview(session,cloud,{'account_id':a,'csv_text':'on,kind,amount,reference\n2026-10-19,expense,3.01,synthetic-1\n2026-10-19,expense,0.001,synthetic-2\n'})
    assert not parsed['saved'] and parsed['valid_rows']==1 and len(parsed['issues'])==1 and len(f.rows(session,cloud,'transaction'))==count
    p=g.prepare(session,cloud,{'request_id':'synthetic-csv','items':parsed['proposed_items']});session.commit();approve(session,cloud,p)
    assert f.import_preview(session,cloud,{'account_id':a,'csv_text':'on,kind,amount,reference\n2026-10-19,expense,3.01,synthetic-1\n'})['valid_rows']==0
    integrity(session,cloud)

@pytest.mark.parametrize('case',['expired','altered','foreign','revoked'])
def test_finance_confirmation_safeguards(session,cloud,case):
    p=preview(session,cloud,'finance_account',{'label':'Synthetic never-created'})
    if case=='expired':
        r=session.get(CoachAction,p['action_id']);r.proposal={**r.proposal,'expires_at':(utc_now()-timedelta(seconds=1)).isoformat()}
    if case=='altered':p['fingerprint']='f'*64
    if case=='foreign':cloud=cloud.model_copy(update={'user_id':'foreign-owner'})
    if case=='revoked':
        from ahsan_os.services.permissions import save_policy
        save_policy(session,cloud,{'explicit_logging':False},1)
    session.commit()
    with pytest.raises(ValueError):approve(session,cloud,p)
    assert not f.rows(session,cloud,'account')

def test_http_owner_auth_and_readback(session,cloud):
    from ahsan_os.api import app,get_session,get_settings
    cloud.chatgpt_connector_enabled=True
    app.dependency_overrides[get_session]=lambda:session;app.dependency_overrides[get_settings]=lambda:cloud
    try:
        with TestClient(app) as c:
            h={'Authorization':'Bearer '+cloud.core_service_secret};payload={'name':'finance','arguments':{}}
            assert c.post('/v1/chatgpt/read',json=payload).status_code==401
            assert c.post('/v1/chatgpt/read',headers=h,json=payload).json()['accounts']==[]
            p=c.post('/v1/chatgpt/preview',headers=h,json={'request_id':'synthetic-http','items':[{'operation':'finance_account','parameters':{'label':'Synthetic HTTP'}}]});assert p.status_code==200
            r=p.json();assert c.post('/v1/chatgpt/confirm',headers=h,json={'action_id':r['action_id'],'fingerprint':r['fingerprint']}).status_code==200
            a=c.post('/v1/chatgpt/read',headers=h,json=payload).json()['accounts'][0];assert a['balance_minor'] is None
            p=c.post('/v1/chatgpt/preview',headers=h,json={'request_id':'synthetic-cancel','items':[{'operation':'finance_account','parameters':{'label':'Synthetic cancelled'}}]}).json()
            binding={'action_id':p['action_id'],'fingerprint':p['fingerprint']}
            assert c.post('/v1/chatgpt/cancel',headers=h,json=binding).json()['state']=='cancelled'
            assert c.post('/v1/chatgpt/confirm',headers=h,json=binding).status_code==409
            assert len(c.post('/v1/chatgpt/read',headers=h,json=payload).json()['accounts'])==1
    finally:app.dependency_overrides.clear()

def test_postgres_financial_concurrent_confirm_and_stale_accounts(pg_engine,cloud):
    with Session(pg_engine) as db:
        a=acct(db,cloud);p=preview(db,cloud,'finance_transaction',{'account_id':a,'on':DAY,'amount_minor':500})
    barrier=Barrier(2)
    def worker(_):
        with Session(pg_engine) as db:
            barrier.wait();return approve(db,cloud,p)['result']
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(worker,range(2)))
    assert results[0]==results[1]
    with Session(pg_engine) as db:
        assert bal(db,cloud,a)=='99500';integrity(db,cloud)
        p1=preview(db,cloud,'finance_transaction',{'account_id':a,'on':DAY,'amount_minor':100})
        p2=preview(db,cloud,'finance_transaction',{'account_id':a,'on':DAY,'amount_minor':200})
    barrier=Barrier(2)
    def competing(p):
        with Session(pg_engine) as db:
            barrier.wait()
            try:approve(db,cloud,p);return 'saved'
            except ValueError:db.rollback();return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as pool:result=list(pool.map(competing,[p1,p2]))
    assert sorted(result)==['conflict','saved']
