from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
import json
import pytest
from fastapi import HTTPException
from ahsan_os import api
from ahsan_os.crypto import generate_keypair, unseal
from ahsan_os.models import Event, Metric, EncryptedEnvelope, JobRun, XPLedger, ContextObservation, DailyPulse
from ahsan_os.schemas import EventCreate, PrivacyClass, AssistantQuery, CommandRequest, ContextObservationIn
from ahsan_os.services.event_store import create_event
from ahsan_os.services.metric_resolution import resolve_metrics
from ahsan_os.services.behavioral import context_load_for_date, record_context_observation
from ahsan_os.services.reporting import ensure_weekly_period, publish_report
from ahsan_os.services.actions import execute_typed_action, ActionConflict
from ahsan_os.services.assistant_tools import execute_read_tool
from ahsan_os.services.costs import record_openai_usage
from ahsan_os.services.records import list_events, event_evidence
from ahsan_os.models import ProjectionOutbox

AT=datetime(2026,10,2,12,tzinfo=timezone.utc)

def test_capabilities_preserve_health_protocol_and_dashboard_scope(settings):
    from fastapi.testclient import TestClient
    from ahsan_os.settings import get_settings
    from ahsan_os.services.pulshealth import pulshealth_capabilities
    api.app.dependency_overrides[get_settings]=lambda:settings
    try:
        client=TestClient(api.app)
        health=client.get('/v1/capabilities',headers={'Authorization':'Bearer health-secret'})
        assert health.status_code==200 and health.json()==pulshealth_capabilities()
        core=client.get('/v1/capabilities',headers={'Authorization':'Bearer core-secret'})
        assert core.status_code==200 and core.json()['private_recall_in_dashboard'] is False
        assert client.get('/v1/capabilities').status_code==401
        assert len([r for r in api.app.routes if getattr(r,'path',None)=='/v1/capabilities'])==1
    finally:
        api.app.dependency_overrides.pop(get_settings,None)

def test_sheets_retry_repairs_secondary_tabs_without_duplicate_rows(session,settings,monkeypatch):
    from ahsan_os.connectors import google
    import re
    event,_=measurement(session,settings,'calls',20,pillar='business')
    event.payload['safe_summary']='=synthetic formula injection'
    settings.google_sheet_id='synthetic-spreadsheet'
    tabs={'Events Export':[], 'Daily Metrics':[], 'Business KPI':[]}
    attempts={'failed':False}
    class Request:
        def __init__(self,fn):self.fn=fn
        def execute(self):return self.fn()
    class Values:
        def batchUpdate(self,**kw):
            assert kw['body']['valueInputOption']=='RAW'
            def write():
                for item in kw['body']['data']:
                    self.update(range=item['range'],body={'values':item['values']},valueInputOption='RAW').execute()
                return {}
            return Request(write)
        def get(self,**kw):
            tab=kw['range'].split('!')[0].strip("'")
            return Request(lambda:{'values':[row[:1] for row in tabs[tab]] if tab=='Events Export' else tabs[tab][:]})
        def append(self,**kw):
            assert kw['valueInputOption']=='RAW'
            tab=kw['range'].split('!')[0].strip("'")
            def write():
                if tab=='Daily Metrics' and not attempts['failed']:
                    attempts['failed']=True;raise ConnectionError('synthetic interrupted projection')
                tabs[tab].extend(kw['body']['values']);return {}
            return Request(write)
        def update(self,**kw):
            assert kw['valueInputOption']=='RAW'
            tab,part=kw['range'].split('!');tab=tab.strip("'")
            def write():
                index=int(re.search(r'A(\d+)',part).group(1))
                if index>1:tabs[tab][index-2]=kw['body']['values'][0]
                return {}
            return Request(write)
    class Sheets:
        def values(self):return Values()
        def get(self,**kw):return Request(lambda:{'sheets':[{'properties':{'title':t}} for t in tabs]})
    monkeypatch.setattr(google,'google_credentials',lambda *a:None)
    monkeypatch.setattr(google,'build',lambda *a,**kw:SimpleNamespace(spreadsheets=lambda:Sheets()))
    with pytest.raises(ConnectionError):google.append_event_to_sheet(session,settings,event)
    google.append_event_to_sheet(session,settings,event)
    google.append_event_to_sheet(session,settings,event)
    assert all(len(rows)==1 for rows in tabs.values())
    assert tabs['Events Export'][0][5]=="'=synthetic formula injection"
    assert tabs['Business KPI'][0][2]==20

def test_archive_restore_revision_and_original_xp(session,settings):
    event,metric=measurement(session,settings,'calls',20,pillar='work')
    before=session.query(XPLedger).count()
    execute_typed_action(session,settings,'archive',{'event_id':event.event_id,'revision':0},'archive-test',True)
    assert resolve_metrics(session,settings.user_id,event.operational_date,event.operational_date)==[]
    assert event_evidence(session,settings.user_id,event.event_id)['lifecycle']['archived']
    assert event.event_id in {r['event_id'] for r in list_events(session,settings.user_id,archived=True)['events']}
    with pytest.raises(ActionConflict):
        execute_typed_action(session,settings,'restore',{'event_id':event.event_id,'revision':0},'stale-restore',True)
    execute_typed_action(session,settings,'restore',{'event_id':event.event_id,'revision':1},'restore-test',True)
    assert resolve_metrics(session,settings.user_id,event.operational_date,event.operational_date)
    assert session.query(XPLedger).count()==before

def test_targeted_retry_does_not_repeat_authorization_failure(session,settings):
    event,_=measurement(session,settings,'steps',200)
    job=ProjectionOutbox(event_id=event.event_id,target='sheets',job_type='event_projection',payload={},
        dedupe_key='retry-test',status='blocked',last_error='authorization_required')
    session.add(job);session.flush()
    with pytest.raises(ActionConflict):
        execute_typed_action(session,settings,'retry_job',{'job_id':job.job_id},'retry-1',True)
    job.last_error='ConnectionError'
    execute_typed_action(session,settings,'retry_job',{'job_id':job.job_id},'retry-2',True)
    assert job.status=='pending' and session.query(Event).count()==1

def test_google_consent_requeues_owner_auth_jobs_but_not_conflicts(session,settings):
    from ahsan_os.connectors.google import requeue_google_projections
    event,_=measurement(session,settings,'steps',20)
    other_event,_=measurement(session,settings.model_copy(update={'user_id':'other'}),'steps',30)
    jobs=[]
    for i,(error,e) in enumerate([('authorization_required',event),('calendar_conflict',event),('authorization_required',other_event)]):
        job=ProjectionOutbox(event_id=e.event_id,target='sheets',job_type='event_projection',payload={},
            dedupe_key='consent-test:'+str(i),status='blocked',last_error=error)
        session.add(job);jobs.append(job)
    session.flush()
    assert requeue_google_projections(session,settings.user_id)==0
    assert requeue_google_projections(session,settings.user_id,authorization_restored=True)==1
    assert [j.status for j in jobs]==['pending','blocked','blocked']

def test_bounded_ai_tools_followup_and_usage_on_fallback(session,settings,monkeypatch):
    from ahsan_os.services import coach
    settings.openai_api_key='synthetic-key-not-a-real-credential'
    requests=[]
    tool=lambda n:SimpleNamespace(type='function_call',name='get_data_coverage',
        arguments=json.dumps({'date_from':None,'date_to':None,'pillar':None,'metric':None}),call_id=str(n))
    outputs=[
        SimpleNamespace(output=[tool(n) for n in range(7)],output_parsed=None,usage=SimpleNamespace(input_tokens=10,output_tokens=10)),
        SimpleNamespace(output=[],output_parsed=None,usage=SimpleNamespace(input_tokens=10,output_tokens=10))]
    def parse(**kwargs):
        requests.append(kwargs);return outputs.pop(0)
    monkeypatch.setattr(coach,'OpenAI',lambda **kwargs:SimpleNamespace(responses=SimpleNamespace(parse=parse)))
    query=AssistantQuery(message='What about work?',history=[{'role':'user','content':'Compare my sleep with business.'}])
    context={'data':{},'range':{'start':'2026-10-01','end':'2026-10-07'},'tools_used':[]}
    reply=coach.smart_coach_reply(session,query,context,settings)
    assert reply and len(requests)==2 and requests[0]['input'][1]['content'].startswith('Compare')
    assert len(context['data']['retrieved'])==6
    assert session.query(JobRun).filter_by(job_name='openai_usage').count()==2
    assert any('Read-tool budget exhausted' in i.get('output','') for i in requests[1]['input'] if isinstance(i,dict))

def measurement(session,settings,name,value,unit='count',source='self_report',pillar='health',at=AT):
    event,_=create_event(session,EventCreate(source='test',source_event_id=f'{source}:{name}:{session.query(Event).count()}',
        event_type=pillar+'.activity',occurred_at_utc=at,source_timezone='Asia/Karachi',operational_timezone='Asia/Karachi',
        privacy_class=PrivacyClass.NON_SENSITIVE,payload={'pillar':pillar},confidence=1),settings)
    event.created_at=at
    metric=Metric(event_id=event.event_id,metric_name=name,value_number=Decimal(str(value)),unit=unit,source=source,
        operational_date=event.operational_date,time_start_utc=at,time_end_utc=at,created_at=at,confidence=Decimal('1'),payload_hash=event.event_id.replace('-','')*2)
    session.add(metric);session.flush();return event,metric

@pytest.mark.parametrize('channel,private,scope',[('telegram',False,'safe'),('system',False,'safe'),('dashboard',True,'safe'),('dashboard',False,'all'),('dashboard',False,'private')])
def test_browser_cannot_escalate_private_recall(session,settings,channel,private,scope):
    query=AssistantQuery(message='show notes',channel=channel,private_recall=private,requested_scope=scope)
    with pytest.raises(HTTPException) as error:
        api.assistant_query(query,'Bearer core-secret',session,settings)
    assert error.value.status_code==403

def test_assistant_receipt_is_idempotent_and_commits_usage(session,settings,monkeypatch):
    calls=[]
    def answer(session,query,context,settings):
        calls.append(query.message);record_openai_usage(session,settings,input_tokens=100,output_tokens=10,operation='synthetic_test');return 'No relevant evidence; nothing changed.'
    monkeypatch.setattr(api,'smart_coach_reply',answer)
    query=AssistantQuery(message='what are my commitments?',source_event_id='qa-assistant')
    first=api.assistant_query(query,'Bearer core-secret',session,settings)
    second=api.assistant_query(query,'Bearer core-secret',session,settings)
    assert first==second and len(calls)==1
    session.rollback()
    assert session.query(JobRun).filter_by(job_name='openai_usage').count()==1
    with pytest.raises(HTTPException) as error:
        api.assistant_query(query.model_copy(update={'message':'different'}),'Bearer core-secret',session,settings)
    assert error.value.status_code==409

def test_alias_conversion_zero_and_source_precedence(session,settings):
    measurement(session,settings,'sleep_hours',9,'hours')
    measurement(session,settings,'sleep_duration',0,'minutes','pulshealth')
    rows=resolve_metrics(session,settings.user_id,date(2026,10,2),date(2026,10,2))
    assert {r['name'] for r in rows}=={'sleep_duration'}
    assert all(r['unit']=='hours' for r in rows)
    result=context_load_for_date(session,settings,date(2026,10,2))
    assert result['components']['sleep_circadian_disruption']==1  # Device zero is not missing or self-reported nine.

def test_business_and_work_calls_do_not_overwrite_each_other(session,settings):
    measurement(session,settings,'calls',100,pillar='business')
    measurement(session,settings,'calls',20,pillar='work')
    rows=resolve_metrics(session,settings.user_id,date(2026,10,2),date(2026,10,2))
    assert {r['name']:r['value'] for r in rows if r['is_current']}=={'business.calls':100,'work.calls':20}

def test_context_and_read_tools_do_not_read_other_owner(session,settings):
    other=settings.model_copy(update={'user_id':'different-owner'})
    measurement(session,other,'sleep_duration',480,'minutes','pulshealth')
    assert context_load_for_date(session,settings,date(2026,10,2))['components']['sleep_circadian_disruption'] is None
    result=execute_read_tool(session,settings,'get_metric_history',{'date_from':'2026-10-02','date_to':'2026-10-02','pillar':None,'metric':None})
    assert result['metrics']==[]

@pytest.mark.parametrize('name,arguments',[('execute_sql',{}),('get_metric_history',{'sql':'SELECT *'}),('get_metric_history',{'date_from':'2020-01-01','date_to':'2026-10-01'}),('get_pillar_summary',{'pillar':'private'})])
def test_read_tool_bounds(session,settings,name,arguments):
    with pytest.raises(ValueError):execute_read_tool(session,settings,name,arguments)

def test_enrichment_preserves_frozen_numbers_and_late_ratings(session,settings):
    measurement(session,settings,'sleep_duration',420,'minutes','pulshealth')
    report=ensure_weekly_period(session,settings,datetime(2026,10,4,12,30,tzinfo=timezone.utc))
    assert report.event_watermark_utc==datetime(2026,10,3,1,tzinfo=timezone.utc)
    first=publish_report(session,report)
    frozen=json.loads(json.dumps(first.content))
    measurement(session,settings,'sleep_duration',60,'minutes','pulshealth',at=datetime(2026,10,2,13,tzinfo=timezone.utc))[1].created_at=datetime(2026,10,4,13,tzinfo=timezone.utc)
    session.add(DailyPulse(user_id=settings.user_id,source_event_id='late-pulse',source_timezone='Asia/Karachi',
        operational_date=date(2026,10,2),occurred_at_utc=AT,mood=1,energy=1,stress=9,timing='retrospective'))
    record_context_observation(session,ContextObservationIn(factor_key='acute_schedule_disruption',intensity='high',occurred_at=AT,
        source='obsidian',source_reference='synthetic-local',evidence_hash='a'*64,confidence=.8),settings)
    report.local_context_status='complete';session.flush()
    enriched=publish_report(session,report,revision_type='enriched')
    assert enriched.revision_number==2
    for key in ('summary','metrics','coverage','period'):assert enriched.content[key]==frozen[key]
    assert enriched.content['context']['local_features'][0]['category']=='acute_schedule_disruption'
    assert first.content==frozen

def test_typed_log_encrypts_narrative_and_retries_once(session,settings):
    private,public=generate_keypair();settings.worker_public_key=public
    parameters={'pillar':'ca_studies','status':'completed','summary':'private synthetic detail','evidence':'solved exercise 1','metric':'lecture_parts','value':1}
    request=CommandRequest(operation='log',parameters=parameters,confirmed=True,source_event_id='synthetic-log')
    first=api.commands(request,'Bearer core-secret',session,settings)
    second=api.commands(request,'Bearer core-secret',session,settings)
    assert first==second and session.query(XPLedger).count()==1
    assert session.query(Metric).one().metric_name=='lecture_parts'
    envelope=session.query(EncryptedEnvelope).one()
    assert parameters['summary'] in unseal(envelope.ciphertext,private).decode()
    assert parameters['summary'] not in json.dumps([e.payload for e in session.query(Event)])
    assert parameters['evidence'] not in json.dumps([e.payload for e in session.query(Event)])

def test_typed_actions_need_confirmation_and_accept_self_reported_completion(session,settings):
    with pytest.raises(ValueError):execute_typed_action(session,settings,'log',{},'qa',False)
    from ahsan_os.crypto import generate_keypair
    _,settings.worker_public_key=generate_keypair()
    result=execute_typed_action(session,settings,'log',{'pillar':'business','status':'completed','summary':'Completed a call'},'qa',True)
    event=session.get(Event,result['event_id'])
    assert event.payload['evidence'] and event.payload['evidence_kind']=='self_reported'
    assert 'Completed a call' not in str(event.payload)

def test_commitment_conflict_and_revision_checks(session,settings):
    parameters={'title':'Synthetic commitment','pillar':'work','start':'2026-10-09T17:00:00+05:00','end':'2026-10-09T18:00:00+05:00'}
    first=execute_typed_action(session,settings,'commitment_create',parameters,'qa-calendar-1',True)
    with pytest.raises(ActionConflict):execute_typed_action(session,settings,'commitment_create',parameters,'qa-calendar-2',True)
    parameters.update(commitment_id=first['commitment_id'],revision=99)
    with pytest.raises(ActionConflict):execute_typed_action(session,settings,'commitment_reschedule',parameters,'qa-calendar-3',True)
