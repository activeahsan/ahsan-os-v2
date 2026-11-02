"""Provider-free deployed-runtime HTTP acceptance in a disposable SQLite DB.

Fresh synthetic keys and owner; never opens the production database or providers.
"""
import json,hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from sqlalchemy import create_engine,select,func
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient
from ahsan_os.api import app,get_settings,get_session
from ahsan_os.settings import Settings
from ahsan_os.database import Base
from ahsan_os import vault_models
from ahsan_os.models import Commitment,XPLedger,ProjectionOutbox,Conversation,utc_now
from ahsan_os.crypto import generate_keypair,generate_symmetric_key
from ahsan_os.services.conversation_history import store_private_turn
from ahsan_os.services import chatgpt_gateway

def main():
    private,public=generate_keypair()
    settings=Settings(_env_file=None,environment='test',database_url='sqlite+pysqlite:///:memory:',
        user_id='isolated-cloud-connector-owner',core_service_secret='synthetic-only',telegram_allowed_user_id=12345,
        chatgpt_connector_enabled=True,openai_api_key='',cloud_vault_enabled=True,cloud_vault_materialization_enabled=True,
        cloud_vault_private_key=private,cloud_vault_public_key=public,cloud_vault_encryption_key=generate_symmetric_key(),
        private_recall_enabled=True,private_index_encryption_key=generate_symmetric_key())
    engine=create_engine(settings.database_url,connect_args={'check_same_thread':False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine,expire_on_commit=False) as db:
        app.dependency_overrides[get_settings]=lambda:settings
        app.dependency_overrides[get_session]=lambda:db
        try:
            with TestClient(app) as c:
                c.headers['Authorization']='Bearer synthetic-only'
                def call(op,p):
                    r=c.post('/v1/chatgpt/'+op,json=p);assert r.status_code==200,(op,r.status_code);return r.json()
                def prep(key,items):return call('preview',{'request_id':key,'items':items})
                def confirm(p):return call('confirm',{'action_id':p['action_id'],'fingerprint':p['fingerprint']})
                p=prep('cloud-create-batch',[{'operation':'commitment_create','parameters':{'title':'Synthetic duplicate','pillar':'personal'}} for _ in range(2)])
                confirm(p);confirm(p)
                rows=list(db.scalars(select(Commitment).order_by(Commitment.created_at,Commitment.commitment_id)))
                assert len(rows)==2
                listing=call('read',{'name':'query_commitments','arguments':{}})
                selected=call('read',{'name':'resolve_selection','arguments':{'selection_id':listing['selection_id'],'position':2}})['selected']
                assert selected['id']==listing['commitments'][1]['id']
                p=prep('cloud-complete-remove',[
                    {'operation':'commitment_complete','parameters':{'commitment_id':rows[0].commitment_id,'revision':1,'completed_on':'today'}},
                    {'operation':'commitment_remove','parameters':{'commitment_id':rows[1].commitment_id,'revision':1}}])
                confirm(p);confirm(p)
                assert rows[0].status=='completed' and rows[1].archived_at
                assert db.scalar(select(func.count()).select_from(XPLedger))==1
                assert db.scalar(select(func.count()).select_from(Commitment))==2
                text='Synthetic quoted journal; bought six books, not read six books.'
                store_private_turn(db,settings,'original-telegram-source','user',text);db.commit()
                message=db.scalar(select(Conversation))
                p=prep('cloud-exact-note',[{'operation':'obsidian_save','parameters':{'message_id':message.conversation_id}}])
                result=confirm(p);assert result['deliveries'][0]['state']=='pending'
                job=db.get(ProjectionOutbox,result['result']['job_ids'][0])
                from ahsan_os.services.vault_processing import materialize_job
                saved=materialize_job(db,settings,job)
                job.status='completed';job.completed_at=utc_now();job.payload={**job.payload,'delivery_documents':saved['documents']};db.commit()
                receipt=call('read',{'name':'action_receipt','arguments':{'action_id':p['action_id']}})
                assert receipt['deliveries'][0]['documents'][0]['online_state']=='saved_online'
                assert not receipt['deliveries'][0]['documents'][0]['devices']
                assert db.scalar(select(func.count()).select_from(Commitment))==2
                assert c.post('/v1/chatgpt/read',headers={'Authorization':''},json={'name':'diagnostics','arguments':{}}).status_code==401
                print('AOS_FINAL:'+json.dumps({'experiment':'deployed-runtime-isolated-connector','model':'none','cases':6,'passed':6,
                    'checks':['two creations retry once','stable ordinal identity','distinct completion/removal atomic','one XP award','quoted original saved encrypted online','unauthenticated rejection'],
                    'usage':{'model_calls':0,'api_cost_usd':0},'shared_month_before_usd':'not queried','shared_month_after_usd':'not queried',
                    'source_sha256':hashlib.sha256(Path(chatgpt_gateway.__file__).read_bytes()).hexdigest(),
                    'limits':'Actual deployed Core HTTP/services and encrypted vault, synthetic isolated state; not ChatGPT UI, real Google write, or phone download.'}))
        finally:app.dependency_overrides.clear()
    engine.dispose()

if __name__=='__main__':main()
