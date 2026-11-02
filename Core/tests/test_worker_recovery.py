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

