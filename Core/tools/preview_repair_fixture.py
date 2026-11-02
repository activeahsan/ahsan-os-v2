"""Loopback-only, in-memory integration fixture. Never connects to production providers."""
import json
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import RLock
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from ahsan_os import api
from ahsan_os.crypto import generate_keypair
from ahsan_os.database import Base, get_session
from ahsan_os.models import DailyPulse, Metric, Profile, Commitment
from ahsan_os.schemas import EventCreate, PrivacyClass
from ahsan_os.services.event_store import create_event, canonical_hash
from ahsan_os.services.reporting import process_report_schedule
from ahsan_os.settings import Settings,get_settings

engine=create_engine('sqlite+pysqlite:///:memory:',connect_args={'check_same_thread':False},poolclass=StaticPool,hide_parameters=True)
Base.metadata.create_all(engine)
private,public=generate_keypair()
settings=Settings(_env_file=None,environment='test',user_id='repair-fixture',database_url='sqlite+pysqlite:///:memory:',
    core_service_secret='local-qa-only',sync_service_secret='fixture-sync',health_ingest_secret='fixture-health',
    openai_api_key='',worker_public_key=public,telegram_bot_username='AhsanOSV2StagingBot',chatgpt_connector_enabled=True)
def session_override():
    with Session(engine,expire_on_commit=False) as session:yield session
api.app.dependency_overrides[get_session]=session_override
api.app.dependency_overrides[get_settings]=lambda:settings
now=datetime.now(timezone.utc)
with Session(engine) as session:
    session.add(Profile(user_id=settings.user_id,operational_timezone='Asia/Karachi'))
    for i in range(125):
        at=now-timedelta(days=i%30)
        pillar=['work','business','health','ca_studies','learning'][i%5]
        event,_=create_event(session,EventCreate(source='synthetic_fixture',source_event_id='fixture:'+str(i),
            event_type=pillar+'.activity',occurred_at_utc=at,operational_timezone='Asia/Karachi',source_timezone='Asia/Karachi',
            privacy_class=PrivacyClass.NON_SENSITIVE,payload={'safe_summary':'Synthetic QA record; not personal evidence.','pillar':pillar},confidence=1),settings)
        if i<30:
            name,unit,value=('sleep_duration','minutes',420) if pillar=='health' else ('lecture_parts','parts',1) if pillar=='ca_studies' else ('calls','count',20)
            session.add(Metric(event_id=event.event_id,metric_name=name,value_number=value,source='synthetic_fixture',unit=unit,
                operational_date=event.operational_date,time_start_utc=at,time_end_utc=at,payload_hash=canonical_hash({'id':i})))
    # Realistic synthetic export: in-bed only, no inferred stages or score.
    from ahsan_os.services.pulshealth import decode_pulshealth_batch,ingest_pulshealth_batch
    end=(now-timedelta(days=1)).replace(hour=20,minute=27,second=0,microsecond=0)
    sample={'uuid':str(uuid.uuid4()),'type':'HKCategoryTypeIdentifierSleepAnalysis','kind':'category',
        'start':(end-timedelta(hours=5,minutes=10)).timestamp()*1000,'end':end.timestamp()*1000,
        'category':0,'sourceName':'Mi Fitness','sourceBundleID':'synthetic.mi-fitness'}
    header={'schemaVersion':1,'clientVersion':'synthetic','batchID':str(uuid.uuid4()),
        'deviceID':'synthetic-phone','type':sample['type'],'reason':'manual','exportedAt':now.timestamp()*1000,
        'sampleCount':1,'deletionCount':0,'routeCount':0,'seriesCount':0,'aggregateCount':0,'activitySummaryCount':0,'profileCount':0}
    ingest_pulshealth_batch(session,decode_pulshealth_batch('\n'.join(json.dumps(x) for x in [header,sample]).encode(),
        content_encoding=None,protocol_header='1'),settings,settings.pulshealth_user_id)
    for index in range(9):
        event,_=create_event(session,EventCreate(source='synthetic_fixture',source_event_id='proposal:'+str(index),
            event_type='plan.commitment',occurred_at_utc=now-timedelta(days=30),operational_timezone='Asia/Karachi',
            source_timezone='Asia/Karachi',privacy_class=PrivacyClass.NON_SENSITIVE,
            payload={'safe_summary':'Synthetic proposal','pillar':'personal'},confidence=1),settings)
        session.add(Commitment(event_id=event.event_id,title='Synthetic commitment '+str(index+1),
            pillar='personal',status='proposed'))
    for name,value,unit in [('body_weight',80,'kg'),('lean_body_mass',60,'kg'),('state_of_mind_valence',0,'valence_-1_to_1')]:
        at=datetime(2026,7,4,12,tzinfo=timezone.utc)
        event,_=create_event(session,EventCreate(source='synthetic_fixture',source_event_id='historical:'+name,
            event_type='health.aggregate',occurred_at_utc=at,operational_timezone='Asia/Karachi',source_timezone='Asia/Karachi',
            privacy_class=PrivacyClass.NON_SENSITIVE,payload={'safe_summary':'Synthetic historical measurement'},confidence=1),settings)
        session.add(Metric(event_id=event.event_id,metric_name=name,value_number=value,unit=unit,source='pulshealth',
            operational_date=event.operational_date,time_start_utc=at,time_end_utc=at,payload_hash=canonical_hash({'name':name})))
    last_sunday=(now-timedelta(days=(now.weekday()-6)%7)).replace(hour=13,minute=0,second=0,microsecond=0)
    process_report_schedule(session,settings,last_sunday)
    session.commit()
client=TestClient(api.app)
request_lock=RLock()

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def handle_request(self):
        if self.headers.get('Authorization')!='Bearer local-qa-only':self.send_error(401);return
        size=int(self.headers.get('Content-Length',0))
        if size>16384:self.send_error(413);return
        # OAuth and actual provider diagnostics are never forwarded by this fixture.
        if self.path.startswith(('/oauth/','/v1/diagnostics/','/v1/connections/google/')):self.send_error(503);return
        body=self.rfile.read(size) if size else None
        with request_lock:
            response=client.request(self.command,self.path,content=body,
                headers={'Authorization':'Bearer local-qa-only','Content-Type':'application/json'})
        self.send_response(response.status_code)
        self.send_header('Content-Type',response.headers.get('Content-Type','application/json'))
        self.send_header('Content-Length',str(len(response.content)))
        self.end_headers();self.wfile.write(response.content)
    do_GET=handle_request
    do_POST=handle_request
    do_PUT=handle_request
    do_DELETE=handle_request

if __name__=='__main__':
    print('Isolated repair fixture ready on http://127.0.0.1:4319',flush=True)
    ThreadingHTTPServer(('127.0.0.1',4319),Handler).serve_forever()
