"""Opt-in isolated PostgreSQL checks; never production providers or data."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from sqlalchemy import select,func
from sqlalchemy.orm import Session
from test_postgres_repair import pg_engine
from ahsan_os.models import CoachAction
from ahsan_os.settings import Settings
from ahsan_os.services.costs import evaluation_accounting,reserve_openai_usage,current_month_estimated_usd
from ahsan_os.services.dialogue import record_result,context


def test_concurrent_evaluation_reservations_share_the_experiment_cap(pg_engine):
    settings=Settings(_env_file=None,environment='test')
    barrier=Barrier(8)
    def reserve(index):
        with evaluation_accounting(pg_engine,'quality-concurrent',limit=Decimal('.002')),Session(pg_engine) as session:
            barrier.wait()
            return reserve_openai_usage(session,settings,input_bound=0,output_bound=2000,operation='synthetic')
    with ThreadPoolExecutor(max_workers=8) as pool:results=list(pool.map(reserve,range(8)))
    assert sum(bool(r) for r in results)==2
    with Session(pg_engine) as session:assert current_month_estimated_usd(session)==Decimal('.002')


def test_concurrent_dialogue_receipts_are_owner_serialized_and_idempotent(pg_engine):
    settings=Settings(_env_file=None,environment='test',core_service_secret='synthetic-key')
    barrier=Barrier(8)
    def record(index):
        with Session(pg_engine) as session:
            barrier.wait()
            record_result(session,settings,'synthetic-source',{'ok':True})
            session.commit()
    with ThreadPoolExecutor(max_workers=8) as pool:list(pool.map(record,range(8)))
    with Session(pg_engine) as session:
        assert session.scalar(select(func.count()).select_from(CoachAction))==1
        assert len(context(session,settings,private_authorized=True))==1
