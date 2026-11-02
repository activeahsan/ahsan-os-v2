"""Opt-in tests against an isolated PostgreSQL database, never production."""
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from threading import Barrier

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session
from ahsan_os.database import Base
from ahsan_os.models import Event, XPLedger, ProjectionOutbox
from ahsan_os.schemas import EventCreate
from ahsan_os.settings import Settings
from ahsan_os.services.costs import reserve_openai_usage, current_month_estimated_usd, record_openai_usage
from ahsan_os.services.event_store import create_event


@pytest.fixture
def pg_engine():
    url=os.getenv('AHSAN_REPAIR_TEST_POSTGRES_URL')
    if not url:
        pytest.skip('Isolated PostgreSQL not configured')
    from sqlalchemy.engine import make_url
    parsed=make_url(url)
    if parsed.host not in {'127.0.0.1','localhost'} or parsed.database!='ahsan_repair_synthetic':
        raise ValueError('Tests require the named loopback-only synthetic database')
    admin=create_engine(url,hide_parameters=True)
    schema='repair_'+uuid.uuid4().hex
    with admin.begin() as c:c.execute(text('CREATE SCHEMA '+schema))
    engine=create_engine(url,hide_parameters=True,pool_size=16,
        connect_args={'options':'-c search_path='+schema})
    Base.metadata.create_all(engine)
    try:yield engine
    finally:
        engine.dispose()
        # The target is the exact newly created random test schema, never public.
        with admin.begin() as c:c.execute(text('DROP SCHEMA '+schema+' CASCADE'))
        admin.dispose()


def test_postgres_prayer_location_preference_revision_serializes(pg_engine):
    from ahsan_os.services.prayers import save_preferences,preferences
    settings=Settings(_env_file=None,environment='test',user_id='synthetic-prayer-owner')
    barrier=Barrier(2)
    def save(index):
        with Session(pg_engine) as session:
            barrier.wait()
            try:
                result=save_preferences(session,settings,{'location':{'latitude':24.861234+index,'longitude':67.071234},'method':1,'school':1,'reminders':[]},1)
                session.commit();return result['version']
            except ValueError:
                session.rollback();return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(save,range(2)))
    assert sorted(map(str,results))==['2','conflict']
    with Session(pg_engine) as session:
        p=preferences(session,settings)
        assert p.version==2 and p.reminders==[] and p.location.longitude==67.07


def test_postgres_concurrent_budget_reservations_and_durable_usage(pg_engine):
    settings=Settings(_env_file=None,environment='test',openai_model='gpt-5.6-luna',
        openai_monthly_hard_ceiling_usd=.012)
    barrier=Barrier(12)
    def reserve(index):
        with Session(pg_engine) as session:
            barrier.wait()
            identity=reserve_openai_usage(session,settings,input_bound=0,output_bound=2000,operation='synthetic')
            session.rollback()
            return identity
    with ThreadPoolExecutor(max_workers=12) as pool:
        results=list(pool.map(reserve,range(12)))
    identities=[x for x in results if x]
    assert len(identities)==5
    with Session(pg_engine) as session:
        assert current_month_estimated_usd(session)==Decimal('.012')
        record_openai_usage(session,settings,input_tokens=0,output_tokens=1000,
            operation='synthetic',reservation_id=identities[0])
        session.rollback()
    with Session(pg_engine) as session:
        assert current_month_estimated_usd(session)==Decimal('.0108')


def test_postgres_first_owner_concurrent_xp_respects_daily_cap(pg_engine):
    settings=Settings(_env_file=None,environment='test',user_id='synthetic-new-owner')
    barrier=Barrier(12)
    def complete(index):
        with Session(pg_engine) as session:
            barrier.wait()
            create_event(session,EventCreate(source='dashboard_command',source_event_id='completion:'+str(index),
                event_type='completion.verified',occurred_at_utc=datetime(2026,10,14,12,tzinfo=timezone.utc),
                operational_timezone='Asia/Karachi',source_timezone='Asia/Karachi',privacy_class='non_sensitive',
                payload={'status':'completed','evidence':'synthetic-owner-statement'},confidence=1),settings)
            session.commit()
    with ThreadPoolExecutor(max_workers=12) as pool:list(pool.map(complete,range(12)))
    with Session(pg_engine) as session:
        assert session.scalar(select(func.count()).select_from(Event))==12
        assert session.scalar(select(func.sum(XPLedger.points)))==60
        assert session.scalar(select(func.count()).select_from(XPLedger))==6


@pytest.mark.parametrize('category,cap',[('completion',60),('outcome',25),('capacity',10),('review',5)])
def test_postgres_concurrent_explicit_category_logging_respects_caps(pg_engine,category,cap):
    from ahsan_os.crypto import generate_keypair
    from ahsan_os.services.actions import execute_typed_action
    _,public=generate_keypair()
    settings=Settings(_env_file=None,environment='test',user_id='synthetic-category-owner',worker_public_key=public)
    barrier=Barrier(12)
    def complete(index):
        with Session(pg_engine) as session:
            parameters={'pillar':'health' if category=='capacity' else 'learning','status':'completed',
                'summary':'Synthetic completed activity','award_category':category}
            if category=='capacity':parameters.update(metric='workout_minutes',value=20)
            barrier.wait()
            execute_typed_action(session,settings,'log',parameters,'synthetic-category:'+str(index),True)
            session.commit()
    with ThreadPoolExecutor(max_workers=12) as pool:list(pool.map(complete,range(12)))
    with Session(pg_engine) as session:
        assert session.scalar(select(func.sum(XPLedger.points)))==cap
        assert session.scalar(select(func.count()).select_from(Event))==12


def test_postgres_queue_skip_locked_claims_are_distinct(pg_engine):
    with Session(pg_engine) as session:
        session.add_all([ProjectionOutbox(user_id='synthetic-owner',target='dashboard',job_type='synthetic',
            payload={},dedupe_key='synthetic:'+str(i)) for i in range(8)])
        session.commit()
    barrier=Barrier(8)
    def claim(index):
        with Session(pg_engine) as session:
            row=session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.status=='pending')
                .order_by(ProjectionOutbox.created_at,ProjectionOutbox.job_id).with_for_update(skip_locked=True).limit(1))
            assert row is not None
            barrier.wait()
            row.status='processing';session.commit()
            return row.job_id
    with ThreadPoolExecutor(max_workers=8) as pool:identities=list(pool.map(claim,range(8)))
    assert len(set(identities))==8


def test_postgres_real_worker_accepts_large_chat_ids_and_ignores_other_owners(pg_engine,monkeypatch):
    from ahsan_os import worker
    from datetime import timedelta
    settings=Settings(_env_file=None,environment='test',user_id='synthetic-large-chat',
        telegram_allowed_user_id=5_000_000_001)
    with Session(pg_engine) as session:
        owned=ProjectionOutbox(target='dashboard',job_type='synthetic',payload={'chat_id':5_000_000_001},
            dedupe_key='large-chat',status='pending')
        other=ProjectionOutbox(target='dashboard',job_type='synthetic',payload={'chat_id':'not-a-number'},
            dedupe_key='other-chat',status='pending')
        session.add_all([owned,other]);session.commit();identity=owned.job_id
    monkeypatch.setattr(worker,'get_settings',lambda:settings)
    monkeypatch.setattr(worker,'SessionLocal',lambda:Session(pg_engine))
    assert worker.process_one_job()
    assert not worker.process_one_job()
    with Session(pg_engine) as session:
        assert session.get(ProjectionOutbox,identity).status=='completed'
        row=session.get(ProjectionOutbox,identity)
        row.status='processing';row.locked_at=datetime.now(timezone.utc)-timedelta(hours=1)
        session.flush()
        assert worker.requeue_stale_jobs(session,user_id=settings.user_id,chat_id=settings.telegram_allowed_user_id)==1


def test_postgres_concurrent_identical_completion_is_one_event_and_award(pg_engine):
    settings=Settings(_env_file=None,environment='test',user_id='synthetic-retry-owner')
    barrier=Barrier(8)
    def retry(index):
        with Session(pg_engine) as session:
            barrier.wait()
            event,created=create_event(session,EventCreate(source='dashboard_command',source_event_id='same-completion',
                event_type='completion.verified',occurred_at_utc=datetime(2026,10,14,12,tzinfo=timezone.utc),
                operational_timezone='Asia/Karachi',source_timezone='Asia/Karachi',privacy_class='non_sensitive',
                payload={'status':'completed','evidence':'synthetic-statement'},confidence=1),settings)
            session.commit()
            return event.event_id,created
    with ThreadPoolExecutor(max_workers=8) as pool:results=list(pool.map(retry,range(8)))
    assert len({identity for identity,created in results})==1
    assert sum(created for identity,created in results)==1
    with Session(pg_engine) as session:
        assert session.scalar(select(func.sum(XPLedger.points)))==10


def test_postgres_dashboard_and_telegram_complete_same_commitment_once(pg_engine):
    from ahsan_os.models import Commitment
    from ahsan_os.services.completion import complete_commitment
    settings=Settings(_env_file=None,environment='test',user_id='synthetic-cross-channel')
    with Session(pg_engine) as session:
        event,_=create_event(session,EventCreate(source='synthetic',source_event_id='proposal',event_type='plan.commitment',
            occurred_at_utc=datetime.now(timezone.utc),source_timezone='Asia/Karachi',operational_timezone='Asia/Karachi',
            privacy_class='non_sensitive',payload={'status':'planned'},confidence=1),settings)
        row=Commitment(event_id=event.event_id,title='Synthetic personal errand',pillar='personal',status='proposed')
        session.add(row);session.commit();identity=row.commitment_id
    barrier=Barrier(8)
    def submit(index):
        with Session(pg_engine) as session:
            barrier.wait()
            receipt=complete_commitment(session,settings,identity,1,timezone_name='Asia/Karachi')
            session.commit();return receipt['event_id']
    with ThreadPoolExecutor(max_workers=8) as pool:ids=list(pool.map(submit,range(8)))
    assert len(set(ids))==1
    with Session(pg_engine) as session:
        assert session.scalar(select(func.count()).select_from(Event).where(Event.event_type=='completion.verified'))==1
        assert session.scalar(select(func.sum(XPLedger.points)))==10


def test_postgres_concurrent_overlapping_calendar_previews_do_not_both_schedule(pg_engine):
    from ahsan_os.services.actions import execute_typed_action,ActionConflict
    from ahsan_os.models import Commitment
    settings=Settings(_env_file=None,environment='test',user_id='synthetic-calendar-owner')
    barrier=Barrier(2)
    def schedule(index):
        with Session(pg_engine) as session:
            barrier.wait()
            try:
                execute_typed_action(session,settings,'commitment_create',
                    {'title':'Synthetic activity '+str(index),'pillar':'business',
                     'start':'2026-10-15T12:00:00+05:00','end':'2026-10-15T13:00:00+05:00'},
                    'synthetic-calendar:'+str(index),True)
                session.commit();return 'scheduled'
            except ActionConflict:
                session.rollback();return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(schedule,range(2)))
    assert sorted(results)==['conflict','scheduled']
    with Session(pg_engine) as session:
        assert session.scalar(select(func.count()).select_from(Commitment))==1


def test_postgres_legacy_migration_encrypts_prose_and_preserves_owner(pg_engine,monkeypatch):
    from alembic import command
    from alembic.config import Config
    from ahsan_os.settings import get_settings
    from ahsan_os.models import Conversation
    from ahsan_os.crypto import decrypt_secret
    from ahsan_os.services.conversation_history import history_key
    from sqlalchemy import inspect
    settings=Settings(_env_file=None,environment='test',core_service_secret='synthetic-migration-key')
    with Session(pg_engine) as session:
        event,_=create_event(session,EventCreate(source='synthetic',source_event_id='legacy-owned',
            event_type='reflection.logged',occurred_at_utc=datetime.now(timezone.utc),
            operational_timezone='Asia/Karachi',source_timezone='Asia/Karachi',privacy_class='non_sensitive',
            payload={},confidence=1),settings)
        row=Conversation(event_id=event.event_id,source='telegram',source_event_id='legacy-owned',
            role='user',content='Synthetic private migration marker',privacy_class='non_sensitive')
        session.add(row);session.commit();identity=row.conversation_id
    with pg_engine.begin() as c:
        schema=c.scalar(text('SELECT current_schema()'))
        c.execute(text('ALTER TABLE conversations DROP COLUMN user_id, DROP COLUMN ciphertext'))
        c.execute(text('ALTER TABLE metrics DROP COLUMN provenance'))
        c.execute(text('ALTER TABLE projection_outbox DROP COLUMN user_id'))
        c.execute(text('ALTER TABLE report_revisions DROP COLUMN narrative'))
        c.execute(text('DROP TABLE health_observations'))
    url=pg_engine.url.set(query={'options':'-c search_path='+schema})
    monkeypatch.setenv('DATABASE_URL',url.render_as_string(hide_password=False))
    monkeypatch.setenv('ENVIRONMENT','test')
    monkeypatch.setenv('CORE_SERVICE_SECRET','synthetic-migration-key')
    monkeypatch.setenv('PRIVATE_INDEX_ENCRYPTION_KEY','')
    get_settings.cache_clear()
    try:
        config=Config('alembic.ini')
        command.stamp(config,'0007_cloud_vault')
        command.upgrade(config,'head')
        command.upgrade(config,'head')
        with Session(pg_engine) as session:
            row=session.get(Conversation,identity)
            assert row.user_id==settings.user_id and row.content=='' and row.privacy_class=='sensitive'
            assert decrypt_secret(row.ciphertext,history_key(settings)).decode()=='Synthetic private migration marker'
        assert set(Base.metadata.tables)<=set(inspect(pg_engine).get_table_names())
    finally:get_settings.cache_clear()


def test_postgres_cutover_preservation_racing_device_edit_keeps_both_versions(pg_engine):
    from ahsan_os.crypto import generate_symmetric_key
    from ahsan_os.obsidian import merge_generated_section
    from ahsan_os.services.cloud_vault import (Mutation, VaultError, owner_vault,
        mutate, read_document, inspect_conflict)
    from ahsan_os.services.vault_cutover import GeneratedMerge, reconcile_generated
    from ahsan_os.vault_models import VaultConflict
    settings=Settings(_env_file=None,environment='test',user_id='synthetic-cutover-owner',
        cloud_vault_enabled=True,cloud_vault_encryption_key=generate_symmetric_key())
    original=merge_generated_section('Synthetic original prose','old','Existing cloud block')
    revised=merge_generated_section('Synthetic revised prose','old','Existing cloud block')
    local=merge_generated_section(original,'missing','Existing Windows block')
    with Session(pg_engine) as session:
        vault=owner_vault(session,settings.user_id,settings)
        created=mutate(session,vault.vault_id,'phone',Mutation(operation_id='created-note',
            kind='create',path='04 Daily/synthetic.md',content=original),settings)
        session.commit();vault_id=vault.vault_id;doc_id=created['document_id']
    barrier=Barrier(2)
    def write(which):
        with Session(pg_engine) as session:
            barrier.wait()
            if which=='device':
                result=mutate(session,vault_id,'phone',Mutation(operation_id='device-edit',kind='update',
                    document_id=doc_id,base_revision=1,content=revised),settings)
                session.commit();return result['status']
            try:
                result=reconcile_generated(session,settings,GeneratedMerge(operation_id='cutover-preservation',
                    document_id=doc_id,base_revision=1,local_content=local,confirmed=True))
                session.commit();return result['status']
            except VaultError as exc:
                session.rollback();assert exc.code=='revision_changed_review_required';return 'stale_preview'
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(write,['device','cutover']))
    with Session(pg_engine) as session:
        current=read_document(session,vault_id,doc_id,settings)
        assert current['revision']==2
        if 'stale_preview' in results:
            assert current['content']==revised
        else:
            assert current['content'].startswith(original) and 'Existing Windows block' in current['content']
            conflict=session.scalar(select(VaultConflict))
            assert inspect_conflict(session,vault_id,conflict.conflict_id,settings)['local_operation']['content']==revised
