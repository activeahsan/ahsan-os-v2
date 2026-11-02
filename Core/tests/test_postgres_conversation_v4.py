"""Concurrency acceptance on the existing opt-in synthetic PostgreSQL fixture."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from datetime import datetime,timezone
from sqlalchemy import select,func
from sqlalchemy.orm import Session
from test_postgres_repair import pg_engine
from ahsan_os.models import DailyPulse,Commitment,XPLedger,utc_now
from ahsan_os.settings import Settings
from ahsan_os.schemas import DailyPulseIn,EventCreate
from ahsan_os.services.behavioral import record_daily_pulse
from ahsan_os.services.event_store import create_event
from ahsan_os.services.commitment_archive import preview_archive,apply_archive
from ahsan_os.services.completion import complete_commitment


def test_postgres_partial_pulse_fields_merge_under_simultaneous_submissions(pg_engine):
    settings=Settings(_env_file=None,environment='test',user_id='synthetic-pulse')
    barrier=Barrier(3);at=utc_now()
    def submit(field):
        with Session(pg_engine) as session:
            barrier.wait()
            record_daily_pulse(session,DailyPulseIn(source_event_id=field,occurred_at=at,
                source_timezone='Asia/Karachi',expected_revision=0,**{field:6}),settings)
            session.commit()
    with ThreadPoolExecutor(max_workers=3) as pool:list(pool.map(submit,['mood','energy','stress']))
    with Session(pg_engine) as session:
        from ahsan_os.services.pulse_state import fold_pulses
        pulse=fold_pulses(list(session.scalars(select(DailyPulse))))
        assert (pulse.mood,pulse.energy,pulse.stress,pulse.revision)==(6,6,6,3)


def test_postgres_same_field_conflict_does_not_silently_overwrite(pg_engine):
    settings=Settings(_env_file=None,environment='test',user_id='synthetic-pulse-conflict')
    barrier=Barrier(8);at=utc_now()
    def submit(index):
        with Session(pg_engine) as session:
            barrier.wait()
            try:
                record_daily_pulse(session,DailyPulseIn(source_event_id=str(index),occurred_at=at,
                    source_timezone='Asia/Karachi',expected_revision=0,energy=index),settings)
                session.commit();return True
            except ValueError:session.rollback();return False
    with ThreadPoolExecutor(max_workers=8) as pool:results=list(pool.map(submit,range(8)))
    assert results.count(True)==1
    with Session(pg_engine) as session:assert session.scalar(select(func.count()).select_from(DailyPulse))==1


def test_postgres_archive_and_completion_are_mutually_exclusive(pg_engine):
    settings=Settings(_env_file=None,environment='test',user_id='synthetic-archive')
    with Session(pg_engine) as session:
        event,_=create_event(session,EventCreate(source='synthetic',source_event_id='plan',event_type='plan.commitment',
            occurred_at_utc=utc_now(),source_timezone='Asia/Karachi',operational_timezone='Asia/Karachi',
            privacy_class='non_sensitive',payload={},confidence=1),settings)
        item=Commitment(event_id=event.event_id,title='Synthetic personal errand',pillar='personal',status='proposed')
        session.add(item);session.flush();identity=item.commitment_id
        manifest=preview_archive(session,settings,[identity],utc_now());session.commit()
    barrier=Barrier(2)
    def apply(kind):
        with Session(pg_engine) as session:
            barrier.wait()
            try:
                if kind=='archive':apply_archive(session,settings,manifest,confirmed=True)
                else:complete_commitment(session,settings,identity,1,timezone_name='Asia/Karachi')
                session.commit();return True
            except ValueError:session.rollback();return False
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(apply,['archive','complete']))
    assert results.count(True)==1
    with Session(pg_engine) as session:
        row=session.get(Commitment,identity)
        assert (row.status=='completed') != bool(row.archived_at)
        assert (session.scalar(select(func.sum(XPLedger.points))) or 0)==(10 if row.status=='completed' else 0)


def test_postgres_additive_time_migration_keeps_existing_event(pg_engine):
    from sqlalchemy import text,inspect
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    import importlib.util
    settings=Settings(_env_file=None,environment='test',user_id='migration-synthetic')
    with Session(pg_engine) as session:
        event,_=create_event(session,EventCreate(source='synthetic',source_event_id='before-migration',event_type='activity.logged',
            occurred_at_utc=utc_now(),source_timezone='Asia/Karachi',operational_timezone='Asia/Karachi',
            privacy_class='non_sensitive',payload={},confidence=1),settings)
        identity=event.event_id;day=event.operational_date;session.commit()
    with pg_engine.begin() as connection:
        connection.execute(text('ALTER TABLE events DROP COLUMN time_policy_version'))
        connection.execute(text('ALTER TABLE report_periods DROP COLUMN policy_meta'))
        spec=importlib.util.spec_from_file_location('synthetic_time_migration','alembic/versions/0013_time_policy.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        with Operations.context(MigrationContext.configure(connection)):module.upgrade()
        row=connection.execute(text('SELECT event_id,operational_date,time_policy_version FROM events WHERE event_id=:id'),{'id':identity}).one()
        assert tuple(row)==(identity,day,1)
        assert 'policy_meta' in {c['name'] for c in inspect(connection).get_columns('report_periods')}


def test_postgres_synthetic_backup_includes_archive_tombstone_and_restores(pg_engine):
    from ahsan_os.services.cloud_backup import snapshot,pack,restore_postgres_isolated,unpack,decode
    from ahsan_os.crypto import generate_symmetric_key
    from test_reliable_telegram import item
    settings=Settings(_env_file=None,environment='test',user_id='synthetic-backup')
    with Session(pg_engine) as session:
        row=item(session,settings);manifest=preview_archive(session,settings,[row.commitment_id],utc_now())
        apply_archive(session,settings,manifest,confirmed=True);session.commit()
    key=generate_symmetric_key();payload=pack(snapshot(pg_engine),key)
    restored=restore_postgres_isolated(payload,key,pg_engine)
    assert restored['verified_rows']>=3
    decoded=unpack(payload,key)
    assert decode(decoded['tables']['commitments'][0]['archived_at']) is not None
    assert any(decode(r['event_type'])=='commitment.archived' for r in decoded['tables']['events'])
