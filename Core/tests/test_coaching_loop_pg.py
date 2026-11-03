"""Real PG owner-lock race, using only the named isolated synthetic database."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from datetime import timedelta
from zoneinfo import ZoneInfo
from sqlalchemy import select,func
from sqlalchemy.orm import Session
from ahsan_os.models import CoachAction,XPLedger,utc_now
from ahsan_os.settings import Settings
from ahsan_os.crypto import generate_symmetric_key
from ahsan_os.services import chatgpt_gateway as g
from test_postgres_repair import pg_engine


def test_pg_competing_main_quests_only_one_accepted(pg_engine):
    s=Settings(_env_file=None,environment='test',user_id='synthetic-quest-owner',
        conversation_encryption_key=generate_symmetric_key())
    barrier=Barrier(2)
    def accept(i):
        with Session(pg_engine) as db:
            barrier.wait()
            try:
                p=g.prepare(db,s,{'request_id':'synthetic-quest-race-'+str(i),'items':[{'operation':'quest_change','parameters':{
                    'title':'Synthetic target '+str(i),'kind':'main','pillar':'business',
                    'start_on':str(utc_now().astimezone(ZoneInfo(s.operational_timezone)).date()),
                    'expires_at':(utc_now()+timedelta(hours=6)).isoformat(),'metric':'business.calls',
                    'unit':'count','measurement_source':'self_report','target':20}}]})
                db.commit();g.confirm(db,s,p['action_id'],p['fingerprint']);db.commit();return 'accepted'
            except ValueError:
                db.rollback();return 'rejected'
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(accept,range(2)))
    assert sorted(results)==['accepted','rejected']
    with Session(pg_engine) as db:
        assert db.scalar(select(func.count()).select_from(CoachAction).where(CoachAction.action_type=='quest_record'))==1
        assert db.scalar(select(func.count()).select_from(XPLedger))==0
