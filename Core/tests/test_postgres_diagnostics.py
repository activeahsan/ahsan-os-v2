"""Collector concurrency uses only the named synthetic loopback database."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Barrier
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from test_postgres_repair import pg_engine
from ahsan_os.models import JobRun
from ahsan_os.settings import Settings
from ahsan_os.services.conversation_diagnostics import collect_daily


def test_postgres_daily_collector_concurrency_creates_one_packet(pg_engine):
    settings = Settings(_env_file=None, environment='test', user_id='diagnostic-synthetic',
                        core_service_secret='synthetic-key', conversation_diagnostics_enabled=True)
    barrier = Barrier(3)
    now = datetime(2026, 10, 16, 5, tzinfo=timezone.utc)
    def collect(_):
        with Session(pg_engine) as session:
            barrier.wait()
            result = collect_daily(session, settings, now)
            session.commit()
            return result
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(collect, range(3)))
    assert sum(r is not None for r in results) == 1
    with Session(pg_engine) as session:
        assert session.scalar(select(func.count()).select_from(JobRun)) == 1


def test_postgres_collector_owner_records_are_independent(pg_engine):
    now = datetime(2026, 10, 16, 5, tzinfo=timezone.utc)
    with Session(pg_engine) as session:
        for owner in ('owner-a', 'owner-b'):
            settings = Settings(_env_file=None, environment='test', user_id=owner,
                core_service_secret='synthetic-key', conversation_diagnostics_enabled=True)
            assert collect_daily(session, settings, now) is not None
            session.commit()
        assert session.scalar(select(func.count()).select_from(JobRun)) == 2


def test_postgres_simultaneous_natural_confirmations_create_one_batch(pg_engine):
    from test_natural_batch_confirmation import preview, TEXT
    from ahsan_os.services.telegram_actions import handle_confirmation
    from ahsan_os.models import Commitment
    settings=Settings(_env_file=None,environment='test',user_id='confirmation-synthetic',core_service_secret='synthetic-key',
                      telegram_natural_batch_confirmation_enabled=True)
    with Session(pg_engine) as session:
        preview(session,settings)
    barrier=Barrier(2)
    def confirm(_):
        with Session(pg_engine) as session:
            barrier.wait()
            result=handle_confirmation(session,settings,TEXT,{'reply_to_message':{'message_id':77}})
            session.commit()
            return result
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(confirm,range(2)))
    assert sum('already confirmed' in result for result in results)==1
    with Session(pg_engine) as session:
        assert session.scalar(select(func.count()).select_from(Commitment))==2
