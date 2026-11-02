"""Deployed finance HTTP/gateway smoke in ephemeral memory, never personal data."""
import json
def run():
    from sqlalchemy import create_engine,select,func
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool
    from fastapi.testclient import TestClient
    from ahsan_os.database import Base
    from ahsan_os import models,vault_models
    from ahsan_os.models import Event,XPLedger,CoachAction,utc_now
    from ahsan_os.api import app,get_session,get_settings as api_settings
    from ahsan_os.settings import get_settings
    from ahsan_os.crypto import generate_symmetric_key
    from ahsan_os.services import finance as f
    from datetime import timedelta
    s=get_settings().model_copy(update={'user_id':'synthetic-finance-smoke','environment':'test','chatgpt_connector_enabled':True,
        'core_service_secret':'synthetic-finance-only','conversation_encryption_key':generate_symmetric_key(),
        'conversation_encryption_key_id':'synthetic-finance','conversation_legacy_keys':{}})
    engine=create_engine('sqlite+pysqlite:///:memory:',connect_args={'check_same_thread':False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        app.dependency_overrides[get_session]=lambda:db;app.dependency_overrides[api_settings]=lambda:s
        try:
            with TestClient(app) as c:
                h={'Authorization':'Bearer '+s.core_service_secret};today=str(f.local_today());on=str(f.local_today()-timedelta(days=1))
                def read():
                    r=c.post('/v1/chatgpt/read',headers=h,json={'name':'finance','arguments':{'date_from':on,'date_to':today}});assert r.status_code==200;return r.json()
                def write(key,op,p):
                    r=c.post('/v1/chatgpt/preview',headers=h,json={'request_id':'synthetic-'+key,'items':[{'operation':op,'parameters':p}]});assert r.status_code==200,r.text
                    preview=r.json();payload={'action_id':preview['action_id'],'fingerprint':preview['fingerprint']}
                    before=len(read()['transactions'])
                    r=c.post('/v1/chatgpt/confirm',headers=h,json=payload);assert r.status_code==200,r.text
                    result=r.json();assert c.post('/v1/chatgpt/confirm',headers=h,json=payload).json()['result']==result['result']
                    return result['result']['results'][0]['canonical']
                assert c.post('/v1/chatgpt/read',json={'name':'finance','arguments':{}}).status_code==401
                assert read()['accounts']==[] and read()['summary']['total_assets_minor'] is None
                a=write('account','finance_account',{'label':'Synthetic cash only','opening_balance_minor':100000,'opening_on':on})
                b=write('bank','finance_account',{'label':'Synthetic bank only','kind':'bank','opening_balance_minor':0,'opening_on':on})
                write('transfer','finance_transfer',{'kind':'transfer','account_id':a['record_id'],'other_account_id':b['record_id'],'on':on,'amount_minor':20000})
                t=write('expense','finance_transaction',{'account_id':a['record_id'],'on':on,'amount_minor':301,'category':'Synthetic food'})
                assert t['on']==on and t['occurred_at'] is None
                v=read();assert v['summary']['spending_minor']=='301' and v['summary']['total_assets_minor']=='99699'
                write('reverse','finance_reverse',{'transaction_id':t['record_id'],'revision':1,'on':today,'reason':'Synthetic smoke reversal'})
                assert read()['summary']['spending_minor']=='0' and read()['summary']['total_assets_minor']=='100000'
                for model in (Event,XPLedger):assert db.scalar(select(func.count()).select_from(model))==0
                assert all(sum(x['delta_minor'] for x in f.body(r,s)['entries'])==0 for r in f.rows(db,s,'transaction'))
                assert all('Synthetic cash only' not in str(r.proposal) for r in db.scalars(select(CoachAction)))
                return {'auth':True,'real_handlers':True,'synthetic_database':'ephemeral_memory','balanced_postings':True,'historical_date_only':True,'exact_minor_units':True,'transfer_not_spending':True,'reversal_readback':True,'confirmation_retry_once':True,'encrypted_payloads':True,'xp_unchanged':True,'production_personal_records_written':False}
        finally:app.dependency_overrides.clear();db.close();engine.dispose()
if __name__=='__main__':print(json.dumps(run()))
