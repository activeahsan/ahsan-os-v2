from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from sqlalchemy import select,func
from sqlalchemy.orm import Session
from test_postgres_repair import pg_engine
from test_commitment_removal import item
from ahsan_os.settings import Settings
from ahsan_os.models import Commitment,Event,XPLedger
from ahsan_os.services.actions import execute_typed_action
from ahsan_os.services.completion import complete_commitment


def test_postgres_simultaneous_cross_channel_removal_returns_one_receipt(pg_engine):
    settings=Settings(_env_file=None,environment='test',user_id='synthetic-remove-retry')
    with Session(pg_engine) as s:
        row=item(s,settings);identity=row.commitment_id;s.commit()
    barrier=Barrier(8)
    def submit(index):
        with Session(pg_engine) as s:
            barrier.wait()
            result=execute_typed_action(s,settings,'commitment_remove',{'commitment_id':identity,'revision':1},str(index),True)
            s.commit();return result
    with ThreadPoolExecutor(max_workers=8) as pool:receipts=list(pool.map(submit,range(8)))
    assert all(r==receipts[0] for r in receipts)
    with Session(pg_engine) as s:
        assert s.get(Commitment,identity).revision==2
        assert s.scalar(select(func.count()).select_from(Event).where(Event.event_type=='commitment.removed'))==1
        assert s.scalar(select(func.count()).select_from(XPLedger))==0


def test_postgres_remove_and_complete_cannot_both_win(pg_engine):
    settings=Settings(_env_file=None,environment='test',user_id='synthetic-remove-completion')
    with Session(pg_engine) as s:
        row=item(s,settings);identity=row.commitment_id;s.commit()
    barrier=Barrier(2)
    def submit(kind):
        with Session(pg_engine) as s:
            barrier.wait()
            try:
                if kind=='remove':execute_typed_action(s,settings,'commitment_remove',{'commitment_id':identity,'revision':1},kind,True)
                else:complete_commitment(s,settings,identity,1,timezone_name='Asia/Karachi')
                s.commit();return True
            except ValueError:s.rollback();return False
    with ThreadPoolExecutor(max_workers=2) as pool:outcomes=list(pool.map(submit,['remove','complete']))
    assert sum(outcomes)==1
