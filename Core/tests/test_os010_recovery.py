"""Synthetic persisted recovery outcomes. No live providers or model grading."""
import json
from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ahsan_os import worker
from ahsan_os.api import app, get_session, get_settings
from ahsan_os.models import CoachAction, ConnectionStatus, Event, JobRun, ProjectionOutbox, XPLedger, utc_now
from ahsan_os.services import worker_recovery as r
from ahsan_os.services.chatgpt_gateway import read
from ahsan_os.services.conversation_history import decrypt_history, encrypt_history
from ahsan_os.services.permissions import save_policy
from test_conversational_notes import cloud
from test_postgres_repair import pg_engine


def queued(session, settings, **values):
    row = ProjectionOutbox(user_id=settings.user_id, target='dashboard', job_type='event_projection',
        payload={}, dedupe_key='recovery-' + uuid4().hex)
    for key, value in values.items():
        setattr(row, key, value)
    session.add(row)
    session.commit()
    return row


def authorize(session, settings, jobs):
    encrypted, digest, body = r.draft(session, settings, [j.job_id for j in jobs])
    action = r.approve(session, settings, encrypted, digest)
    session.commit()
    return settings.model_copy(update={'worker_execution_mode': 'recover',
        'worker_recovery_action_id': action.action_id, 'worker_recovery_fingerprint': digest}), body


def use_worker(session, settings, monkeypatch):
    monkeypatch.setattr(worker, 'get_settings', lambda: settings)
    monkeypatch.setattr(worker, 'SessionLocal', lambda: Session(session.get_bind(), expire_on_commit=False))


def test_stale_heartbeat_not_healthy_in_connector(session, settings):
    session.add(ConnectionStatus(integration='cloud_worker', status='healthy',
        last_success_at=utc_now()-timedelta(days=1), details={'build': 'synthetic'}))
    session.commit()
    data = read(session, settings, 'diagnostics', {})
    assert data['worker']['status'] == 'offline'
    assert data['worker']['stored_status'] == 'healthy'
    row = session.get(ConnectionStatus, 'cloud_worker')
    row.last_success_at = utc_now()
    session.commit()
    assert read(session, settings, 'diagnostics', {})['worker']['status'] == 'healthy'


def test_observation_no_claim_no_maintenance_no_providers(session, settings, monkeypatch):
    job = queued(session, settings)
    mode = settings.model_copy(update={'worker_execution_mode': 'observe'})
    use_worker(session, mode, monkeypatch)
    monkeypatch.setattr(worker, 'schedule_due_checkins', lambda *a: pytest.fail('No scheduling'))
    monkeypatch.setattr(worker, 'process_report_schedule', lambda *a: pytest.fail('No reports'))
    monkeypatch.setattr(worker, 'process_envelope_retention', lambda *a, **kw: pytest.fail('No retention'))
    monkeypatch.setattr(worker, 'send_message', lambda *a: pytest.fail('No delivery'))
    assert worker.process_one_job() is False
    worker.maintenance_tick()
    session.expire_all()
    assert session.get(ProjectionOutbox, job.job_id).status == 'pending'
    assert session.get(ProjectionOutbox, job.job_id).attempts == 0
    assert session.scalar(select(func.count()).select_from(XPLedger)) == 0
    heartbeat = session.get(ConnectionStatus, 'cloud_worker')
    assert heartbeat.details['execution_mode'] == 'observe'
    assert heartbeat.details['queue_processing_enabled'] is False


def test_signed_pagination_watermark_no_foreign_or_new_jobs(session, settings):
    jobs = [queued(session, settings, created_at=utc_now()-timedelta(minutes=5)) for _ in range(5)]
    foreign = queued(session, settings, user_id='foreign-owner')
    page = r.inventory(session, settings, limit=2)
    assert sum(x['count'] for x in page['summary']) == 5
    newer = queued(session, settings)
    ids = [x['job_id'] for x in page['jobs']]
    while page['next_cursor']:
        page = r.inventory(session, settings, limit=2, cursor=page['next_cursor'])
        ids += [x['job_id'] for x in page['jobs']]
    assert set(ids) == {j.job_id for j in jobs}
    assert len(ids) == len(set(ids)) and newer.job_id not in ids and foreign.job_id not in ids
    with pytest.raises(ValueError):
        r.inventory(session, settings, cursor='forged')


def test_http_inventory_owner_auth_and_cursor(session, settings):
    queued(session, settings)
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session] = lambda: session
    try:
        with TestClient(app) as client:
            assert client.get('/v1/system/jobs').status_code == 401
            response = client.get('/v1/system/jobs', headers={'Authorization': 'Bearer core-secret'})
            assert response.status_code == 200
            assert len(response.json()['jobs'][0]['state_fingerprint']) == 64
            assert client.get('/v1/system/jobs?cursor=forged',
                headers={'Authorization': 'Bearer core-secret'}).status_code == 422
            identity = response.json()['jobs'][0]['job_id']
            assert client.get('/v1/system/recovery-manifest', params={'job_id': identity}).status_code == 401
            packet = client.get('/v1/system/recovery-manifest', params={'job_id': identity},
                headers={'Authorization': 'Bearer core-secret'})
            assert packet.status_code == 200 and packet.json()['approved'] is False
            assert session.scalar(select(func.count()).select_from(CoachAction)) == 0
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize('change', ['payload', 'attempts', 'policy', 'digest', 'encrypted', 'destination'])
def test_changed_manifest_or_targets_cannot_approve(session, settings, change):
    job = queued(session, settings, payload={'private': 'SyntheticNeverPrint'})
    encrypted, digest, body = r.draft(session, settings, [job.job_id])
    assert b'SyntheticNeverPrint' not in encrypted and 'SyntheticNeverPrint' not in str(body)
    if change == 'payload': job.payload = {'different': True}
    elif change == 'attempts': job.attempts += 1
    elif change == 'policy': save_policy(session, settings, {'note_changes': False}, 1)
    elif change == 'digest': digest = '0' * 64
    elif change == 'destination': settings = settings.model_copy(update={'google_sheet_id': 'changed-target'})
    else: encrypted = encrypted[:-1] + bytes([encrypted[-1] ^ 1])
    session.commit()
    with pytest.raises(Exception):
        r.approve(session, settings, encrypted, digest)
    session.rollback()
    assert session.get(ProjectionOutbox, job.job_id).status == 'pending'


@pytest.mark.parametrize('values,disposition', [
    ({'target': 'telegram_inbound', 'status': 'blocked'}, 'requires_review'),
    ({'target': 'telegram', 'last_error': 'delivery_unknown'}, 'uncertain'),
    ({'target': 'workspace_document', 'status': 'processing', 'locked_at': utc_now()}, 'uncertain'),
    ({'last_error': 'calendar_conflict'}, 'conflicting'),
    ({'event_id': next(iter(r.DATE_REPAIR_HOLDS))}, 'requires_review'),
])
def test_unsafe_jobs_not_approved(session, settings, values, disposition):
    # Date-hold case is an isolated SQLite fixture with no linked real event.
    job = queued(session, settings, **values)
    assert r.classify(job) == disposition
    if job.event_id:
        # An invalid/missing event is also excluded by ownership scope.
        with pytest.raises(ValueError): r.draft(session, settings, [job.job_id])
    else:
        encrypted, digest, _ = r.draft(session, settings, [job.job_id])
        with pytest.raises(ValueError): r.approve(session, settings, encrypted, digest)


def test_recovery_same_id_once_ignores_other_jobs(session, settings, monkeypatch):
    selected = queued(session, settings)
    untouched = queued(session, settings)
    mode, _ = authorize(session, settings, [selected])
    use_worker(session, mode, monkeypatch)
    assert worker.process_one_job()
    assert worker.process_one_job() is False
    session.expire_all()
    assert session.get(ProjectionOutbox, selected.job_id).status == 'completed'
    assert session.get(ProjectionOutbox, selected.job_id).attempts == 1
    assert session.get(ProjectionOutbox, untouched.job_id).attempts == 0
    assert session.get(CoachAction, mode.worker_recovery_action_id).status == 'completed'
    assert session.scalar(select(func.count()).select_from(XPLedger)) == 0


def test_expired_reminder_cancelled_no_delivery(session, settings, monkeypatch):
    run = JobRun(job_name='scheduled_occurrence', status='scheduled', detail={})
    session.add(run); session.commit()
    job = queued(session, settings, target='telegram', payload={'routine_notification': True,
        'expires_at': (utc_now()-timedelta(hours=3)).isoformat(), 'checkin_run_id': run.run_id},
        available_at=utc_now()+timedelta(hours=10))
    mode, _ = authorize(session, settings, [job])
    use_worker(session, mode, monkeypatch)
    monkeypatch.setattr(worker, 'send_message', lambda *a: pytest.fail('Expired reminder sent'))
    assert worker.process_one_job()
    session.expire_all()
    assert session.get(ProjectionOutbox, job.job_id).status == 'cancelled'
    assert session.get(ProjectionOutbox, job.job_id).attempts == 0
    assert session.get(JobRun, run.run_id).status == 'expired'


def test_restart_after_claim_requires_review(session, settings, monkeypatch):
    job = queued(session, settings)
    mode, _ = authorize(session, settings, [job])
    action = session.get(CoachAction, mode.worker_recovery_action_id)
    r.progress(action, job.job_id, 'processing')
    job.status = 'processing'; job.locked_at = utc_now()
    session.commit()
    use_worker(session, mode, monkeypatch)
    with pytest.raises(ValueError): worker.process_one_job()
    session.expire_all()
    assert session.get(ProjectionOutbox, job.job_id).status == 'processing'


def test_policy_revocation_after_approval_blocks_claim(session, settings, monkeypatch):
    job = queued(session, settings)
    mode, _ = authorize(session, settings, [job])
    save_policy(session, settings, {'note_changes': False}, 1); session.commit()
    use_worker(session, mode, monkeypatch)
    with pytest.raises(ValueError): worker.process_one_job()
    session.expire_all()
    assert session.get(ProjectionOutbox, job.job_id).attempts == 0


def test_manifest_batch_bound(session, settings):
    with pytest.raises(ValueError): r.draft(session, settings, ['x'] * 26)


def test_cross_owner_and_expired_cursor_rejected(session, settings):
    for _ in range(3): queued(session, settings)
    page = r.inventory(session, settings, limit=1)
    with pytest.raises(ValueError):
        r.inventory(session, settings.model_copy(update={'user_id': 'foreign'}), cursor=page['next_cursor'])
    with pytest.raises(ValueError):
        r.inventory(session, settings, cursor=page['next_cursor'], include_terminal=True)


def test_exact_note_recovery_saved_online_once_no_device_claim(session, cloud, monkeypatch):
    from ahsan_os.services import chatgpt_gateway as g
    from ahsan_os.vault_models import VaultDocument, VaultRevision
    from ahsan_os.services.cloud_vault import read_document
    text = 'Synthetic exact journal: bought books; no reading completion.'
    preview = g.prepare(session, cloud, {'request_id': 'os010-note-test', 'items': [
        {'operation': 'obsidian_save', 'parameters': {'text': text}}]})
    session.commit()
    result = g.confirm(session, cloud, preview['action_id'], preview['fingerprint'])
    session.commit()
    job = session.get(ProjectionOutbox, result['result']['job_ids'][0])
    mode, _ = authorize(session, cloud, [job])
    use_worker(session, mode, monkeypatch)
    assert worker.process_one_job()
    assert worker.process_one_job() is False
    session.expire_all()
    receipt = g.receipt(session, cloud, preview['action_id'])
    assert receipt['deliveries'][0]['state'] == 'completed'
    assert receipt['deliveries'][0]['documents'][0]['online_state'] == 'saved_online'
    assert receipt['deliveries'][0]['documents'][0]['devices'] == []
    document = session.scalar(select(VaultDocument))
    assert text in read_document(session, document.vault_id, document.document_id, cloud)['content']
    assert session.scalar(select(func.count()).select_from(VaultRevision)) == 1
    assert session.scalar(select(func.count()).select_from(XPLedger)) == 0
    # The save notification is new work, not implicitly part of the approved batch.
    assert session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.target == 'telegram')).status == 'pending'


def test_failed_provider_blocks_batch_no_blind_retry(session, settings, monkeypatch):
    from ahsan_os.schemas import EventCreate
    from ahsan_os.services.event_store import create_event
    event, _ = create_event(session, EventCreate(source='synthetic', source_event_id='provider-failure',
        event_type='observation.synthetic', occurred_at_utc=utc_now(), source_timezone='UTC',
        operational_timezone='Asia/Karachi', privacy_class='non_sensitive', payload={}), settings)
    session.commit()
    job = queued(session, settings, target='sheets', event_id=event.event_id)
    mode, _ = authorize(session, settings, [job])
    use_worker(session, mode, monkeypatch)
    calls = []
    def provider(*args):
        calls.append('possibly written')
        raise TimeoutError('synthetic acknowledgement lost')
    monkeypatch.setattr(worker, 'append_event_to_sheet', provider)
    assert worker.process_one_job()
    with pytest.raises(ValueError): worker.process_one_job()
    session.expire_all()
    assert len(calls) == 1
    assert session.get(CoachAction, mode.worker_recovery_action_id).status == 'blocked'


def test_postgres_concurrent_recovery_one_claim(pg_engine, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from ahsan_os.settings import Settings
    s = Settings(_env_file=None, environment='test', user_id='os010-synthetic', core_service_secret='test-only')
    with Session(pg_engine) as db:
        job = queued(db, s)
        identity = job.job_id
        mode, _ = authorize(db, s, [job])
    monkeypatch.setattr(worker, 'get_settings', lambda: mode)
    monkeypatch.setattr(worker, 'SessionLocal', lambda: Session(pg_engine, expire_on_commit=False))
    barrier = Barrier(4)
    def process(index):
        barrier.wait()
        try: return worker.process_one_job()
        except ValueError: return 'in_flight_review'
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(process, range(4)))
    assert sum(x is True for x in results) == 1
    with Session(pg_engine) as db:
        assert db.get(ProjectionOutbox, identity).status == 'completed'
        assert db.get(ProjectionOutbox, identity).attempts == 1
        assert db.scalar(select(func.count()).select_from(XPLedger)) == 0


def test_actual_sheets_projection_reconciles_existing_event_id(session, settings, monkeypatch):
    from ahsan_os.connectors import google
    from ahsan_os.schemas import EventCreate
    from ahsan_os.services.event_store import create_event
    from types import SimpleNamespace
    event, _ = create_event(session, EventCreate(source='synthetic', source_event_id='sheet-recovery',
        event_type='observation.synthetic', occurred_at_utc=utc_now(), source_timezone='UTC',
        operational_timezone='Asia/Karachi', privacy_class='non_sensitive', payload={}), settings)
    session.commit()
    exported = []
    def get(**kw):
        return SimpleNamespace(execute=lambda: {'values': exported} if 'range' in kw else {'sheets': []})
    def append(**kw):
        def execute(): exported.extend(kw['body']['values']); return {}
        return SimpleNamespace(execute=execute)
    service = SimpleNamespace(get=get, append=append)
    service.spreadsheets = lambda: service
    service.values = lambda: service
    monkeypatch.setattr(google, 'google_credentials', lambda *a: None)
    monkeypatch.setattr(google, 'build', lambda *a, **kw: service)
    job = queued(session, settings, target='sheets', event_id=event.event_id)
    mode, _ = authorize(session, settings, [job])
    use_worker(session, mode, monkeypatch)
    assert worker.process_one_job()
    assert worker.process_one_job() is False
    # Reconcile the same event after a hypothetical lost external acknowledgement.
    google.append_event_to_sheet(session, settings, event)
    assert len(exported) == 1 and exported[0][0] == event.event_id


def test_already_completed_manifest_does_not_execute_again(session, settings, monkeypatch):
    job = queued(session, settings, status='completed', completed_at=utc_now())
    mode, _ = authorize(session, settings, [job])
    use_worker(session, mode, monkeypatch)
    assert worker.process_one_job() is False
    session.expire_all()
    assert session.get(ProjectionOutbox, job.job_id).attempts == 0


def test_normal_mode_preserves_date_error_hold(session, settings, monkeypatch):
    from ahsan_os.schemas import EventCreate
    from ahsan_os.services.event_store import create_event
    event, _ = create_event(session, EventCreate(source='synthetic', source_event_id='date-error-hold',
        event_type='observation.synthetic', occurred_at_utc=utc_now(), source_timezone='UTC',
        operational_timezone='Asia/Karachi', privacy_class='non_sensitive', payload={}), settings)
    event.event_id = next(iter(r.DATE_REPAIR_HOLDS)); session.commit()
    held = queued(session, settings, event_id=event.event_id)
    normal = queued(session, settings)
    use_worker(session, settings, monkeypatch)
    assert r.date_repairs_pending(session, settings)
    assert worker.process_one_job()
    assert worker.process_one_job() is False
    session.expire_all()
    assert session.get(ProjectionOutbox, held.job_id).attempts == 0
    assert session.get(ProjectionOutbox, normal.job_id).status == 'completed'
