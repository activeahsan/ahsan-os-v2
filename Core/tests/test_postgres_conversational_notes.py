import asyncio,json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from sqlalchemy import select,func
from sqlalchemy.orm import Session
from test_postgres_repair import pg_engine
from test_conversational_notes import update
from ahsan_os.crypto import generate_keypair,generate_symmetric_key
from ahsan_os.settings import Settings
from ahsan_os.models import CoachAction,Commitment,EncryptedEnvelope,ProjectionOutbox,XPLedger
from ahsan_os.services.telegram import process_telegram_update
from ahsan_os.services.telegram_intake import enqueue_update


def test_concurrent_quoted_note_previews_share_one_approved_write(pg_engine):
    private,public=generate_keypair()
    settings=Settings(_env_file=None,environment='test',user_id='synthetic-note-owner',
        telegram_allowed_user_id=12345,core_service_secret='synthetic-secret',cloud_vault_enabled=True,
        cloud_vault_materialization_enabled=True,cloud_vault_private_key=private,cloud_vault_public_key=public,
        cloud_vault_encryption_key=generate_symmetric_key())
    original=update('A synthetic original journal to save exactly.',1000,1000)
    with Session(pg_engine) as s:enqueue_update(s,settings,json.dumps(original).encode())
    barrier=Barrier(4)
    def preview(i):
        with Session(pg_engine,expire_on_commit=False) as s:
            barrier.wait()
            return asyncio.run(process_telegram_update(s,settings,json.dumps(update('I want you to save it in Obsidian',1100+i,1100+i,original['message'])).encode()))
    with ThreadPoolExecutor(max_workers=4) as pool:results=list(pool.map(preview,range(4)))
    assert len({r['action_id'] for r in results})==1
    with Session(pg_engine) as s:
        assert s.scalar(select(func.count()).select_from(CoachAction).where(CoachAction.action_type=='obsidian_write'))==1
        assert s.scalar(select(func.count()).select_from(EncryptedEnvelope).where(EncryptedEnvelope.source=='telegram_obsidian_write'))==1
        assert s.scalar(select(func.count()).select_from(Commitment))==0
        assert s.scalar(select(func.count()).select_from(XPLedger))==0
        assert not s.scalar(select(ProjectionOutbox).where(ProjectionOutbox.target=='obsidian'))
    barrier=Barrier(4)
    def confirm(i):
        with Session(pg_engine,expire_on_commit=False) as s:
            barrier.wait()
            return asyncio.run(process_telegram_update(s,settings,json.dumps(update('confirm',1200+i,1200+i)).encode()))
    with ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(confirm,range(4)))
    with Session(pg_engine) as s:
        assert s.scalar(select(func.count()).select_from(ProjectionOutbox).where(ProjectionOutbox.target=='obsidian'))==1
