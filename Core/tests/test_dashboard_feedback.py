from datetime import timedelta
from sqlalchemy import select,func
from ahsan_os.models import ProjectionOutbox,Event,Metric,ConnectionStatus,utc_now
from ahsan_os.services.connections import effective_connection_status
from ahsan_os.services.dashboard_brief import evidence_brief
from test_healthysync import payload,metric,send

def test_health_upload_queues_exact_idempotent_projection_paths(session,settings):
    p=payload();p['metrics']=[metric()];send(session,settings,p)
    jobs=list(session.scalars(select(ProjectionOutbox)))
    assert {j.target for j in jobs}=={'dashboard','sheets','obsidian'}
    assert all(j.user_id==settings.user_id for j in jobs)
    send(session,settings,p)
    assert session.scalar(select(func.count()).select_from(ProjectionOutbox))==3

def test_raw_overlapping_samples_do_not_project_a_fake_step_total(session,settings):
    p=payload();p['metrics']=[metric(metadata={})];send(session,settings,p)
    assert session.scalar(select(func.count()).select_from(ProjectionOutbox))==0

def test_empty_brief_is_honest_and_read_only(session,settings):
    before=session.scalar(select(func.count()).select_from(Event))
    brief=evidence_brief(session,settings)
    assert brief['observations']==[] and brief['approved_reviews']==[]
    assert session.scalar(select(func.count()).select_from(Event))==before

def test_drive_readiness_does_not_fake_a_backup_upload():
    old=utc_now()-timedelta(days=10)
    row=ConnectionStatus(integration='google_drive',status='connected',last_success_at=old,
        details={'access_checked_at':utc_now().isoformat(),'access_readable':True})
    assert effective_connection_status(row)=='connected'
    assert row.last_success_at==old
    row.details={'access_checked_at':utc_now().isoformat(),'access_readable':False}
    assert effective_connection_status(row)=='stale'

def test_drive_permission_error_is_not_hidden_by_read_check():
    row=ConnectionStatus(integration='google_drive',status='requires_authorization',manual_intervention_required=True,
        details={'access_checked_at':utc_now().isoformat(),'access_readable':True})
    assert effective_connection_status(row)=='requires_authorization'

def test_google_check_requires_owner_service_auth(session,settings,monkeypatch):
    from fastapi.testclient import TestClient
    from ahsan_os.api import app,get_session,get_settings
    app.dependency_overrides[get_session]=lambda:session
    app.dependency_overrides[get_settings]=lambda:settings
    try:assert TestClient(app).post('/v1/connections/google/check').status_code==401
    finally:app.dependency_overrides.clear()

def test_google_read_check_preserves_last_upload_timestamp(session,settings,monkeypatch):
    from ahsan_os.api import check_google_access
    import googleapiclient.discovery
    from ahsan_os.connectors import google
    from types import SimpleNamespace
    class Read:
        def files(self):return self
        def list(self,**kw):return self
        def spreadsheets(self):return self
        def get(self,**kw):return self
        def execute(self):return {}
    monkeypatch.setattr(google,'google_credentials',lambda db,s:None)
    monkeypatch.setattr(googleapiclient.discovery,'build',lambda *a,**kw:Read())
    old=utc_now()-timedelta(days=10)
    row=ConnectionStatus(integration='google_drive',status='configured',last_success_at=old,details={})
    session.add(row);session.commit()
    result=check_google_access('Bearer '+settings.core_service_secret,session,settings)
    assert result['results']['google_drive']=='readable'
    assert row.details['access_readable'] and effective_connection_status(row)=='connected'
    assert row.last_success_at.date()==old.date()

def test_import_note_preserves_measurement_day_not_just_upload_day():
    from ahsan_os.obsidian import event_sections
    sections=event_sections({'event_id':'synthetic','operational_date':'2026-11-04','event_type':'health.daily_aggregates','source':'healthysync',
        'payload':{'metrics':[{'name':'steps','value':100,'unit':'steps','measurement_date':'2026-11-02'},{'name':'steps','value':200,'unit':'steps','measurement_date':'2026-11-03'}]}})
    assert all('measured 2026-11-02' in text and 'measured 2026-11-03' in text for _,_,text in sections)

def test_health_backfill_does_not_block_api_event_loop(session,settings,monkeypatch):
    import asyncio,threading,time,httpx
    from ahsan_os.api import app,get_session,get_settings
    from ahsan_os.services import healthysync
    started=threading.Event();release=threading.Event()
    def blocked(*args):started.set();release.wait(2);return {'ok':True}
    settings.healthysync_ingest_secret='synthetic-health-secret'
    monkeypatch.setattr(healthysync,'ingest',blocked)
    app.dependency_overrides[get_session]=lambda:session
    app.dependency_overrides[get_settings]=lambda:settings
    async def verify():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://synthetic') as client:
            begin=time.monotonic()
            task=asyncio.create_task(client.post('/api/apple-health/sync',headers={'Authorization':'Bearer synthetic-health-secret'},json={}))
            try:
                while not started.is_set():await asyncio.sleep(.01)
                response=await client.get('/healthz')
                assert response.status_code==200 and time.monotonic()-begin<1
            finally:release.set();await task
    try:asyncio.run(verify())
    finally:app.dependency_overrides.clear();release.set()
