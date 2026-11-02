"""Actual HTTP/services/persistence, network denied; no model comprehension claim."""
from datetime import timedelta
import pytest
from sqlalchemy import select,func
from fastapi.testclient import TestClient
from ahsan_os.api import app,get_session,get_settings
from ahsan_os.models import Commitment,CoachAction,XPLedger,ProjectionOutbox,Conversation,utc_now
from ahsan_os.services import chatgpt_gateway as g
from ahsan_os.services.conversation_history import store_private_turn
from test_conversational_notes import cloud
from test_reliable_telegram import item
from test_postgres_repair import pg_engine

def preview(db,s,op,p,key='synthetic-request'):
    return g.prepare(db,s,{'request_id':key,'items':[{'operation':op,'parameters':p}]})

def approve(db,s,p):return g.confirm(db,s,p['action_id'],p['fingerprint'])

def test_completion_retry_without_creation(session,cloud):
    row=item(session,cloud,'Take a shower');session.commit()
    args={'commitment_id':row.commitment_id,'revision':1,'completed_on':'today'}
    p=preview(session,cloud,'commitment_complete',args);session.commit()
    result=approve(session,cloud,p);session.commit()
    assert row.status=='completed' and result['state']=='completed'
    assert session.scalar(select(func.count()).select_from(Commitment))==1
    assert session.scalar(select(func.count()).select_from(XPLedger))==1
    assert approve(session,cloud,p)==g.receipt(session,cloud,p['action_id'])
    assert preview(session,cloud,'commitment_complete',args)['state']=='completed'

def test_distinct_duplicates_atomic_rollback(session,cloud):
    a=item(session,cloud,'Read book');b=Commitment(event_id=a.event_id,title=a.title,pillar='personal',status='confirmed');session.add(b);session.commit()
    raw={'request_id':'duplicates-test','items':[
        {'operation':'commitment_complete','parameters':{'commitment_id':a.commitment_id,'revision':1,'completed_on':'today'}},
        {'operation':'commitment_remove','parameters':{'commitment_id':b.commitment_id,'revision':1}}]}
    p=g.prepare(session,cloud,raw);session.commit();b.revision=2;session.commit()
    with pytest.raises(ValueError):approve(session,cloud,p)
    session.rollback();session.refresh(a);assert a.status!='completed'
    assert session.scalar(select(func.count()).select_from(XPLedger))==0
    b.revision=1;session.commit();approve(session,cloud,p);session.commit()
    assert a.status=='completed' and b.archived_at
    assert session.scalar(select(func.count()).select_from(XPLedger))==1

def test_unscheduled_batch_no_calendar(session,cloud):
    raw={'request_id':'natural-confirm-test','items':[{'operation':'commitment_create','parameters':{'title':t,'pillar':'personal'}} for t in ['Collect passport','Visit book fair']]}
    p=g.prepare(session,cloud,raw);session.commit()
    approve(session,cloud,p);session.commit();approve(session,cloud,p);session.commit()
    assert session.scalar(select(func.count()).select_from(Commitment))==2
    assert session.scalar(select(func.count()).select_from(ProjectionOutbox).where(ProjectionOutbox.target=='calendar'))==0
    raw['items'][0]['parameters']['title']='changed'
    with pytest.raises(ValueError):g.prepare(session,cloud,raw)

def test_quoted_note_exact_encrypted_queued(session,cloud):
    original='A synthetic journal. I bought books, not read them.'
    store_private_turn(session,cloud,'source-example','user',original);session.commit()
    message=session.scalar(select(Conversation))
    p=preview(session,cloud,'obsidian_save',{'message_id':message.conversation_id});session.commit()
    assert original not in str(session.get(CoachAction,p['action_id']).proposal)
    result=approve(session,cloud,p);session.commit()
    assert result['result']['results'][0]['state']=='queued' and result['deliveries'][0]['state']=='pending'
    assert session.scalar(select(func.count()).select_from(Commitment))==0
    from ahsan_os.models import EncryptedEnvelope
    from ahsan_os.crypto import unseal
    import json
    env=session.scalar(select(EncryptedEnvelope).where(EncryptedEnvelope.source=='telegram_obsidian_write'))
    assert json.loads(unseal(env.ciphertext,cloud.cloud_vault_private_key))['obsidian_write']['text']==original

@pytest.mark.parametrize('case',['expired','altered','foreign','revoked'])
def test_confirmation_guards(session,cloud,case):
    p=preview(session,cloud,'commitment_create',{'title':'Synthetic plan','pillar':'personal'});session.commit()
    row=session.get(CoachAction,p['action_id'])
    if case=='expired':row.proposal={**row.proposal,'expires_at':(utc_now()-timedelta(seconds=1)).isoformat()}
    if case=='altered':p['fingerprint']='f'*64
    if case=='foreign':cloud=cloud.model_copy(update={'user_id':'another-owner'})
    if case=='revoked':
        from ahsan_os.services.permissions import save_policy
        save_policy(session,cloud,{'commitment_changes':False},1)
    session.commit()
    with pytest.raises(ValueError):approve(session,cloud,p)
    assert session.scalar(select(func.count()).select_from(Commitment))==0

def test_http_auth_flag_and_context(session,cloud):
    cloud.chatgpt_connector_enabled=True
    store_private_turn(session,cloud,'telegram-source','user','The book fair explained the walking.');session.commit()
    app.dependency_overrides[get_session]=lambda:session
    app.dependency_overrides[get_settings]=lambda:cloud
    try:
        with TestClient(app) as client:
            payload={'name':'conversation_context','arguments':{}}
            assert client.post('/v1/chatgpt/read',json=payload).status_code==401
            headers={'Authorization':'Bearer '+cloud.core_service_secret}
            r=client.post('/v1/chatgpt/read',headers=headers,json=payload)
            assert r.status_code==200 and 'book fair' in r.json()['exchanges'][0]['text']
            assert client.post('/v1/chatgpt/read',headers=headers,json={**payload,'owner':'injected'}).status_code==409
            cloud.chatgpt_connector_enabled=False
            assert client.post('/v1/chatgpt/read',headers=headers,json=payload).status_code==404
    finally:app.dependency_overrides.clear()

def test_selection_uses_stored_order_and_detects_drift(session,cloud):
    a=item(session,cloud,'Same title');b=item(session,cloud,'Same title');session.commit()
    found=g.read(session,cloud,'query_commitments',{});session.commit()
    selected=g.read(session,cloud,'resolve_selection',{'selection_id':found['selection_id'],'position':2})['selected']
    assert selected['id']==found['commitments'][1]['id']
    session.get(Commitment,selected['id']).revision+=1;session.commit()
    with pytest.raises(ValueError):g.read(session,cloud,'resolve_selection',{'selection_id':found['selection_id'],'position':2})

def test_compound_pulse_and_context_are_not_commitments(session,cloud):
    raw={'request_id':'compound-pulse','items':[
        {'operation':'daily_pulse','parameters':{'energy':6,'mood':7,'stress':3}},
        {'operation':'retain_context','parameters':{'text':'Book fair was enjoyable; this is context, not reading completion.'}}]}
    p=g.prepare(session,cloud,raw);session.commit();approve(session,cloud,p);session.commit()
    from ahsan_os.models import DailyPulse
    pulse=session.scalar(select(DailyPulse))
    assert (pulse.energy,pulse.mood,pulse.stress)==(6,7,3)
    assert session.scalar(select(func.count()).select_from(Commitment))==0
    assert g.read(session,cloud,'conversation_context',{})['exchanges']

def test_postgres_concurrent_connector_confirm(pg_engine):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy.orm import Session
    from ahsan_os.settings import Settings
    s=Settings(_env_file=None,environment='test',user_id='chatgpt-synthetic',core_service_secret='synthetic-only')
    with Session(pg_engine) as db:
        row=item(db,s,'Take a shower');db.commit()
        p=preview(db,s,'commitment_complete',{'commitment_id':row.commitment_id,'revision':1,'completed_on':'today'});db.commit()
    barrier=Barrier(4)
    def confirm(i):
        with Session(pg_engine) as db:
            barrier.wait();result=approve(db,s,p);db.commit();return result['state']
    with ThreadPoolExecutor(max_workers=4) as pool:assert list(pool.map(confirm,range(4)))==['completed']*4
    with Session(pg_engine) as db:
        assert db.scalar(select(func.count()).select_from(Commitment))==1
        assert db.scalar(select(func.count()).select_from(XPLedger))==1
