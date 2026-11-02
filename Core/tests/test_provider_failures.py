import json
import httplib2
import pytest
from googleapiclient.errors import HttpError
from ahsan_os.services.provider_failures import google_failure
from ahsan_os.worker import _authorization_failure


@pytest.mark.parametrize('status,reason,category,permanent',[
    (401,'authError','authorization_required',True),
    (403,'insufficientPermissions','authorization_required',True),
    (403,'forbidden','permission_denied',True),
    (403,'userRateLimitExceeded','quota_limited',False),
    (429,'rateLimitExceeded','quota_limited',False),
    (400,'badRequest','invalid_request',True),
    (404,'notFound','resource_not_found',True),
    (503,'backendError','provider_unavailable',False),
])
def test_google_errors_are_distinct_and_content_free(status,reason,category,permanent):
    error=HttpError(httplib2.Response({'status':str(status)}),json.dumps({'error':{
        'message':'synthetic-sensitive-message','errors':[{'reason':reason}]}}).encode(),
        uri='https://example.invalid/synthetic-sensitive-path?token=synthetic-secret')
    failure=google_failure(error)
    assert failure.category==category and failure.permanent==permanent and failure.http_status==status
    assert 'sensitive' not in str(failure) and 'token' not in str(failure)
    assert _authorization_failure(error)==(category=='authorization_required')


def test_opaque_google_error_does_not_leak_content_or_mistake_url_for_auth():
    error=HttpError(httplib2.Response({'status':'500'}),b'not JSON',uri='https://example.invalid/401')
    assert google_failure(error).category=='provider_unavailable'
    assert not _authorization_failure(error)


@pytest.mark.parametrize('status,reason,category,job_status',[
    (403,'forbidden','permission_denied','blocked'),
    (403,'insufficientPermissions','authorization_required','blocked'),
    (429,'rateLimitExceeded','quota_limited','pending'),
    (400,'badRequest','invalid_request','blocked'),
])
def test_worker_records_provider_reason_without_sensitive_message(session,settings,monkeypatch,caplog,status,reason,category,job_status):
    from datetime import datetime,timezone
    from sqlalchemy.orm import Session
    from ahsan_os import worker
    from ahsan_os.models import Event,ProjectionOutbox,ConnectionStatus
    from ahsan_os.schemas import EventCreate
    from ahsan_os.services.event_store import create_event
    from ahsan_os.operational_time import ensure_aware
    now=datetime(2026,10,14,10,tzinfo=timezone.utc)
    event,_=create_event(session,EventCreate(source='synthetic',source_event_id='provider-failure',
        event_type='health.aggregate',occurred_at_utc=now,source_timezone='UTC',operational_timezone='UTC',
        privacy_class='non_sensitive',payload={}),settings)
    job=ProjectionOutbox(user_id=settings.user_id,event_id=event.event_id,target='sheets',job_type='event_projection',
        dedupe_key='synthetic-provider-failure',payload={},available_at=now)
    session.add(job);session.commit();identity=job.job_id
    monkeypatch.setattr(worker,'SessionLocal',lambda:Session(session.get_bind()))
    monkeypatch.setattr(worker,'get_settings',lambda:settings)
    monkeypatch.setattr(worker,'utc_now',lambda:now)
    def fail(*args):
        raise HttpError(httplib2.Response({'status':str(status)}),json.dumps({'error':{
            'message':'synthetic-sensitive-message','errors':[{'reason':reason}]}}).encode(),
            uri='https://example.invalid/private-path?token=synthetic-secret')
    monkeypatch.setattr(worker,'append_event_to_sheet',fail)
    assert worker.process_one_job()
    session.expire_all();job=session.get(ProjectionOutbox,identity)
    assert job.last_error==category and job.status==job_status
    assert job.payload['provider_http_status']==status
    assert session.get(ConnectionStatus,'google_sheets').failure_category==category
    if category=='quota_limited':assert (ensure_aware(job.available_at)-now).total_seconds()>=60
    assert 'sensitive-message' not in caplog.text and 'private-path' not in caplog.text and 'synthetic-secret' not in caplog.text
