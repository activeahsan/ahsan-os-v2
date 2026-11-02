from datetime import timedelta

from ahsan_os.models import ProjectionOutbox, utc_now
from ahsan_os.worker import requeue_stale_jobs


def test_worker_restart_requeues_only_stale_processing_jobs(session):
    stale = ProjectionOutbox(
        target="dashboard",
        job_type="event_projection",
        payload={},
        dedupe_key="stale-job",
        status="processing",
        locked_at=utc_now() - timedelta(minutes=30),
    )
    fresh = ProjectionOutbox(
        target="dashboard",
        job_type="event_projection",
        payload={},
        dedupe_key="fresh-job",
        status="processing",
        locked_at=utc_now(),
    )
    session.add_all([stale, fresh])
    session.flush()

    assert requeue_stale_jobs(session) == 1
    assert stale.status == "pending"
    assert stale.last_error == "worker_restart_recovery"
    assert fresh.status == "processing"


def test_desktop_boundary_preserves_old_processing_and_blocked(session):
    boundary = utc_now() - timedelta(hours=1)
    old = ProjectionOutbox(target='dashboard',job_type='event_projection',payload={},
        dedupe_key='old-before-desktop',status='processing',
        created_at=boundary-timedelta(days=1),locked_at=utc_now()-timedelta(minutes=30))
    new = ProjectionOutbox(target='dashboard',job_type='event_projection',payload={},
        dedupe_key='new-after-desktop',status='processing',
        created_at=boundary+timedelta(minutes=1),locked_at=utc_now()-timedelta(minutes=30))
    blocked = ProjectionOutbox(target='telegram_inbound',job_type='telegram_update',payload={},
        dedupe_key='retained-blocked',status='blocked',created_at=boundary-timedelta(days=1))
    session.add_all([old,new,blocked]);session.flush()
    assert requeue_stale_jobs(session,not_before=boundary)==1
    assert old.status=='processing' and blocked.status=='blocked'
    assert new.status=='pending'


def test_desktop_boundary_rejects_naive_timestamp(settings):
    import pytest
    from ahsan_os.settings import Settings
    with pytest.raises(ValueError):
        Settings(_env_file=None,worker_jobs_not_before='2026-11-02T12:00:00')


def test_desktop_claim_ignores_historical_inbound_without_blocking_new(session, settings, monkeypatch):
    from sqlalchemy.orm import Session
    from ahsan_os import worker
    from ahsan_os.services import telegram_intake
    boundary = utc_now() - timedelta(hours=1)
    settings.worker_jobs_not_before = boundary
    settings.worker_execution_mode = 'normal'
    old = ProjectionOutbox(user_id=settings.user_id, target='telegram_inbound', job_type='telegram_update',
        payload={'update_id':1}, dedupe_key='historical-pending', status='pending',
        created_at=boundary-timedelta(days=1))
    busy = ProjectionOutbox(user_id=settings.user_id, target='telegram_inbound', job_type='telegram_update',
        payload={'update_id':2}, dedupe_key='historical-processing', status='processing',
        created_at=boundary-timedelta(days=1), locked_at=utc_now())
    new = ProjectionOutbox(user_id=settings.user_id, target='telegram_inbound', job_type='telegram_update',
        payload={'update_id':3}, dedupe_key='prospective-inbound', status='pending',
        created_at=boundary+timedelta(minutes=1))
    session.add_all([old,busy,new]); session.commit()
    observed=[]
    async def receive(db,cfg,job):
        observed.append(job.job_id)
    monkeypatch.setattr(telegram_intake,'process_incoming',receive)
    monkeypatch.setattr(worker,'get_settings',lambda:settings)
    monkeypatch.setattr(worker,'SessionLocal',lambda:Session(session.bind,expire_on_commit=False))
    assert worker.process_one_job()
    session.expire_all()
    assert observed==[new.job_id]
    assert old.status=='pending' and busy.status=='processing'
    assert new.status=='completed'
    assert not worker.process_one_job()

