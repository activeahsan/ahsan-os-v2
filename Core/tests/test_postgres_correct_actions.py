"""Actual PostgreSQL locks/transactions; no external services or paid models."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from sqlalchemy import select,func
from sqlalchemy.orm import Session
from test_postgres_repair import pg_engine
from test_reliable_telegram import item
from ahsan_os.settings import Settings
from ahsan_os.models import Commitment,XPLedger,CoachAction,ProjectionOutbox,utc_now
from ahsan_os.services.commitment_dialogue import handle,bind_delivery
from ahsan_os.services.telegram_actions import handle_confirmation
from ahsan_os.services.telegram_delivery import queue_private_reply
from ahsan_os.services.conversation_history import store_private_turn


def settings():
    return Settings(_env_file=None,environment='test',user_id='correct-actions-synthetic',
        core_service_secret='synthetic-only',telegram_allowed_user_id=12345,telegram_operation_state_enabled=True)


def test_postgres_simultaneous_completions_have_one_effect(pg_engine):
    s=settings()
    with Session(pg_engine) as db:
        row=item(db,s,'Take a shower');identity=row.commitment_id;db.commit()
    barrier=Barrier(4)
    def complete(i):
        with Session(pg_engine) as db:
            barrier.wait()
            reply=handle(db,s,{},'Mark shower as complete','synthetic-'+str(i),'Asia/Karachi')
            db.commit();return reply
    with ThreadPoolExecutor(max_workers=4) as pool:results=list(pool.map(complete,range(4)))
    assert sum('Already completed' in r for r in results)==3
    with Session(pg_engine) as db:
        assert db.get(Commitment,identity).status=='completed'
        assert db.scalar(select(func.count()).select_from(XPLedger))==1
        assert db.scalar(select(func.count()).select_from(Commitment))==1


def test_postgres_concurrent_mixed_confirms_are_atomic(pg_engine):
    s=settings()
    with Session(pg_engine) as db:
        a=item(db,s,'Take a shower');b=Commitment(event_id=a.event_id,title=a.title,pillar='personal')
        db.add(b);db.commit()
        text='Take any one, mark it complete, and delete the other'
        preview=handle(db,s,{},text,'synthetic-preview','Asia/Karachi')
        store_private_turn(db,s,'synthetic-preview','user',text)
        store_private_turn(db,s,'synthetic-preview','assistant',preview)
        job=queue_private_reply(db,s,'synthetic-preview',preview);job.status='completed';job.completed_at=utc_now()
        job.payload={**job.payload,'message_ids':[77]};bind_delivery(db,s,'synthetic-preview',job);db.commit()
    barrier=Barrier(3)
    def confirm(i):
        with Session(pg_engine) as db:
            barrier.wait()
            reply=handle_confirmation(db,s,'confirm',{'reply_to_message':{'message_id':77}},source_id='synthetic-confirm-'+str(i))
            db.commit();return reply
    with ThreadPoolExecutor(max_workers=3) as pool:results=list(pool.map(confirm,range(3)))
    assert sum('Already confirmed' in r for r in results)==2
    with Session(pg_engine) as db:
        assert db.scalar(select(func.count()).select_from(Commitment).where(Commitment.archived_at.is_not(None)))==1
        assert db.scalar(select(func.count()).select_from(Commitment).where(Commitment.status=='completed'))==1
        assert db.scalar(select(func.count()).select_from(XPLedger))==1


def test_postgres_worker_claims_ready_updates_in_update_id_order(pg_engine,monkeypatch):
    s=settings()
    from ahsan_os.services.telegram_intake import enqueue_update
    with Session(pg_engine) as db:
        for uid in (2002,2001):
            raw={'update_id':uid,'message':{'date':int(utc_now().timestamp()),'text':'Synthetic short question',
                'from':{'id':12345},'chat':{'id':12345,'type':'private'}}}
            enqueue_update(db,s,json.dumps(raw).encode())
    seen=[]
    async def process(db,config,job):
        seen.append(job.payload['update_id']);job.status='completed'
    monkeypatch.setattr('ahsan_os.worker.get_settings',lambda:s)
    monkeypatch.setattr('ahsan_os.worker.SessionLocal',lambda:Session(pg_engine))
    monkeypatch.setattr('ahsan_os.services.telegram_intake.process_incoming',process)
    from ahsan_os.worker import process_one_job
    assert process_one_job() and process_one_job()
    assert seen==[2001,2002]
