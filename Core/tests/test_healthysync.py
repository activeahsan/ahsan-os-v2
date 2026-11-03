"""Synthetic HealthySync payloads only; no phone, model or external requests."""
import copy
from datetime import datetime,timezone
from uuid import uuid4
import pytest
from sqlalchemy import select,func
from ahsan_os.models import Event,Metric,CoachAction,XPLedger
from ahsan_os.services import healthysync as h
from ahsan_os.services.metric_resolution import resolve_metrics

def payload():
    return {'schema_version':2,'device_id':'synthetic-phone','export_id':str(uuid4()),
        'generated_at':datetime.now(timezone.utc).isoformat(),'timezone':'Asia/Karachi','source':'ios-healthkit',
        'date_range':{'start':'2026-11-01T19:00:00Z','end':'2026-11-02T19:00:00Z'},'metrics':[],'workouts':[],'deletions':[]}
def metric(value=100,identity='aggregate:steps:2026-11-02',**extra):
    return {'id':identity,'type':'step_count','value':value,'unit':'count','start_at':'2026-11-01T19:00:00Z',
        'end_at':'2026-11-02T19:00:00Z','source_name':'HealthKit Statistics','metadata':{'aggregation':'daily_sum'},**extra}
def send(session,settings,p):
    settings.healthysync_ingest_secret='synthetic-health-only-secret'
    value=h.ingest(session,settings,p,p['device_id']);session.commit();return value
def current(session,settings,name):
    from datetime import date
    return [r for r in resolve_metrics(session,settings.user_id,date(2026,11,1),date(2026,11,4)) if r['name']==name and r['is_current']]

def test_snapshot_retries_updates_and_reversion_preserve_originals(session,settings):
    p=payload();p['metrics']=[metric()]
    a=send(session,settings,p)
    count=session.scalar(select(func.count()).select_from(Event))
    assert send(session,settings,p)==a
    assert session.scalar(select(func.count()).select_from(Event))==count
    for number in [200,100]:
        p=payload();p['metrics']=[metric(number)];send(session,settings,p)
        assert current(session,settings,'steps')[0]['value']==number
    assert len(list(session.scalars(select(Metric))))==3
    assert session.scalar(select(func.count()).select_from(XPLedger))==0

def test_raw_duplicates_and_snapshot_not_added_together(session,settings):
    p=payload();p['metrics']=[metric(30,'healthkit:'+str(uuid4()),metadata={}),metric(20,'healthkit:'+str(uuid4()),metadata={})]
    assert send(session,settings,p)['received']==2
    assert current(session,settings,'steps')==[]  # raw overlapping device totals are not authoritative
    q=payload();q['metrics']=p['metrics'];assert send(session,settings,q)['duplicates']==2
    q=payload();q['metrics']=[metric(100)];send(session,settings,q)
    q=payload();q['metrics']=[metric(10,'healthkit:'+str(uuid4()),metadata={})]
    assert send(session,settings,q)['awaiting_snapshot']==1
    assert current(session,settings,'steps')[0]['value']==100

def test_deletion_unknown_not_zero_and_refresh_can_restore(session,settings):
    p=payload();p['metrics']=[metric()];send(session,settings,p)
    q=payload();q['deletions']=[{'id':p['metrics'][0]['id'],'kind':'metric'}];send(session,settings,q)
    assert current(session,settings,'steps')==[]
    # Tombstoned identities never resurrect; a refreshed day's new aggregate can.
    q=payload();q['metrics']=[metric(75,'aggregate:replacement')];send(session,settings,q)
    assert current(session,settings,'steps')[0]['value']==75

def test_sleep_uuid_replay_stages_and_source(session,settings):
    p=payload();identity='healthkit:'+str(uuid4())
    p['metrics']=[metric(3600,identity,type='sleep_analysis',unit='seconds',start_at='2026-11-01T22:00:00Z',end_at='2026-11-01T23:00:00Z',source_name='Mi Fitness',metadata={'sleep_stage':'asleep_deep'})]
    send(session,settings,p)
    assert current(session,settings,'sleep_duration')[0]['value']==1
    q=payload();q['metrics']=p['metrics'];assert send(session,settings,q)['duplicates']==1
    q=payload();q['deletions']=[{'id':identity,'kind':'metric'}];send(session,settings,q)
    assert current(session,settings,'sleep_duration')==[]

def test_workouts_retry_safe_missing_energy_unknown_and_delete(session,settings):
    p=payload();identity='healthkit:'+str(uuid4())
    p['workouts']=[{'id':identity,'activity_type':'walking','start_at':'2026-11-02T08:00:00Z',
        'end_at':'2026-11-02T08:30:00Z','duration_seconds':1800,'source_name':'Synthetic Watch'}]
    send(session,settings,p)
    assert current(session,settings,'workout_duration')[0]['value']==30
    assert current(session,settings,'workout_energy')==[]
    q=payload();q['workouts']=p['workouts'];send(session,settings,q)
    assert current(session,settings,'workout_duration')[0]['value']==30
    q=payload();q['deletions']=[{'id':identity,'kind':'workout'}];send(session,settings,q)
    assert current(session,settings,'workout_duration')==[]

def test_scope_privacy_conflict_and_rollback(session,settings):
    p=payload();p['metrics']=[metric(),metric(type='sexual_activity',metadata={'private':'DO NOT PERSIST'})]
    assert send(session,settings,p)['ignored_by_policy']==1
    stored=[str(r.proposal) for r in session.scalars(select(CoachAction))]
    assert 'DO NOT PERSIST' not in str(stored) and 'HealthKit Statistics' not in str(stored)
    bad=copy.deepcopy(p);bad['metrics'][0]['value']=500
    with pytest.raises(ValueError):send(session,settings,bad)
    session.rollback()
    q=payload();q['device_id']='another-device'
    with pytest.raises(PermissionError):send(session,settings,q)
    session.rollback()
    assert current(session,settings,'steps')[0]['value']==100

def test_http_auth_scope_atomic_validation_and_response(session,settings):
    from fastapi.testclient import TestClient
    from ahsan_os.api import app,get_session,get_settings
    settings.healthysync_ingest_secret='synthetic-health-only-secret'
    app.dependency_overrides[get_session]=lambda:session;app.dependency_overrides[get_settings]=lambda:settings
    try:
        client=TestClient(app);p=payload();p['metrics']=[metric()]
        url='/api/apple-health/sync';headers={'Authorization':'Bearer '+settings.healthysync_ingest_secret,'X-Device-Id':p['device_id']}
        assert client.post(url,json=p).status_code==401
        assert client.get('/api/apple-health/status').status_code==401
        assert client.get('/api/apple-health/status',headers=headers).json()['ready'] is True
        assert client.post(url,json=p,headers={**headers,'Authorization':'Bearer '+settings.core_service_secret}).status_code==401
        bad=copy.deepcopy(p);bad['metrics'].append(metric(unit='invalid'))
        assert client.post(url,json=bad,headers=headers).status_code==409
        assert session.scalar(select(func.count()).select_from(Event))==0
        response=client.post(url,json=p,headers=headers)
        assert response.status_code==200 and response.json()['ok'] is True
    finally:app.dependency_overrides.clear()
