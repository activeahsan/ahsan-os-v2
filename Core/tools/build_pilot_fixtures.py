"""Produce synthetic actual-Core HTTP results for read-only adapter checks."""
import argparse,json,os
from pathlib import Path
from unittest.mock import patch


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    with patch.dict(os.environ,{'DATABASE_URL':'sqlite+pysqlite:///:memory:','ENVIRONMENT':'test'},clear=True):
        from ahsan_os.settings import Settings
        Settings.model_config={**Settings.model_config,'env_file':None}
        from ahsan_os.api import app,get_session,get_settings
        from ahsan_os.database import Base
        from ahsan_os import models,vault_models
        from ahsan_os.services.event_store import create_event
        from ahsan_os.services.completion import complete_commitment
        from ahsan_os.schemas import EventCreate
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from sqlalchemy.pool import StaticPool
        from fastapi.testclient import TestClient
        engine=create_engine('sqlite+pysqlite:///:memory:',connect_args={'check_same_thread':False},poolclass=StaticPool)
        Base.metadata.create_all(engine)
        settings=Settings(_env_file=None,environment='test',database_url='sqlite+pysqlite:///:memory:',
            user_id='synthetic-pilot-owner',core_service_secret='synthetic-owner-secret',
            telegram_allowed_user_id=12345,openai_api_key='')
        with Session(engine,expire_on_commit=False) as db:
            ids=[]
            for i,title in enumerate(('Take a shower','Read Meditations')):
                event,_=create_event(db,EventCreate(source='pilot',source_event_id=str(i),event_type='plan.commitment',occurred_at_utc=models.utc_now(),source_timezone='Asia/Karachi',operational_timezone='Asia/Karachi',privacy_class='non_sensitive',payload={'safe_summary':title},confidence=1),settings)
                row=models.Commitment(event_id=event.event_id,title=title,pillar='personal',status='confirmed')
                db.add(row);db.commit();ids.append(row.commitment_id)
            receipt=complete_commitment(db,settings,ids[0],1,timezone_name='Asia/Karachi');db.commit()
            before={'events':db.query(models.Event).count(),'commitments':db.query(models.Commitment).count(),'xp':db.query(models.XPLedger).count()}
            def session_override():yield db
            app.dependency_overrides[get_session]=session_override
            app.dependency_overrides[get_settings]=lambda:settings
            with TestClient(app) as client:
                responses={}
                for path in ('/v1/assistant/permissions','/v1/dashboard/today','/v1/dashboard/calendar','/v1/routine','/v1/scheduler/decisions','/v1/events/'+receipt['event_id']):
                    r=client.get(path,headers={'Authorization':'Bearer synthetic-owner-secret'});r.raise_for_status();responses[path]=r.json()
                unauth=client.get('/v1/dashboard/calendar').status_code
            after={'events':db.query(models.Event).count(),'commitments':db.query(models.Commitment).count(),'xp':db.query(models.XPLedger).count()}
            data={'responses':responses,'receipt':receipt,'before':before,'after':after,'unauthenticated_status':unauth}
            args.output.write_text(json.dumps(data,default=str),encoding='utf8')
            print(json.dumps({'actual_core_http_reads':len(responses),'reads_unchanged':before==after,'unauthenticated_status':unauth,'synthetic_only':True}))
        app.dependency_overrides.clear();engine.dispose()


if __name__=='__main__':main()
