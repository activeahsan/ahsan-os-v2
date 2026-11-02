import pytest
from datetime import datetime,date,timezone,timedelta
from sqlalchemy import select,func
from ahsan_os.models import Event,CoachAction,ProjectionOutbox,XPLedger,utc_now
from ahsan_os.services.worker_recovery import DATE_REPAIR_TARGETS
from ahsan_os.services import date_projection_release as r
from ahsan_os.services.event_store import queue_projection
from ahsan_os.services.chatgpt_gateway import unpack,pack
from test_conversational_notes import cloud

def repaired(s,c):
    repair='a'*64
    s.add(CoachAction(user_id=c.user_id,action_type='date_reattribution',status='completed',idempotency_key='os009-reattribution:'+repair,proposal={}))
    for identity,on in DATE_REPAIR_TARGETS.items():
        e=Event(event_id=identity,user_id=c.user_id,source='synthetic',source_event_id=identity,event_type='personal.activity',occurred_at_utc=datetime(2026,10,18,tzinfo=timezone.utc),source_timezone='Asia/Karachi',operational_timezone='Asia/Karachi',operational_date=date.fromisoformat(on),privacy_class='non_sensitive',payload={'date_reattribution':{'repair':repair}})
        s.add(e);s.flush()
        for target in ('dashboard','sheets','obsidian'):queue_projection(s,event_id=identity,target=target,job_type='event_projection',payload={'event_id':identity},dedupe_key=identity+target)
    s.commit();return repair

def test_exact_release_retry_and_no_canonical_effects(session,cloud):
    packet=r.prepare(session,cloud,repaired(session,cloud));session.commit()
    with pytest.raises(ValueError):r.approve(session,cloud,packet,packet['fingerprint'])
    result=r.approve(session,cloud,packet,packet['fingerprint'],production_approved=True);session.commit()
    assert len(result['job_ids'])==12
    assert r.approve(session,cloud,packet,packet['fingerprint'],production_approved=True)['state']=='already_approved'
    jobs=list(session.scalars(select(ProjectionOutbox)))
    assert all(r.validate_claim(session,cloud,j) for j in jobs)
    assert session.scalar(select(func.count()).select_from(Event))==4
    assert session.scalar(select(func.count()).select_from(XPLedger))==0
    jobs[0].payload={**jobs[0].payload,'event_id':'forged'}
    assert not r.validate_claim(session,cloud,jobs[0])

@pytest.mark.parametrize('change',['attempt','event','expired','foreign'])
def test_release_rejects_drift(session,cloud,change):
    packet=r.prepare(session,cloud,repaired(session,cloud));session.commit()
    if change=='attempt':session.scalar(select(ProjectionOutbox)).attempts=1
    if change=='event':session.scalar(select(Event)).payload={'changed':True}
    if change=='foreign':cloud=cloud.model_copy(update={'user_id':'foreign-owner'})
    if change=='expired':
        plan=unpack(packet['ciphertext'],cloud);plan['expires_at']=(utc_now()-timedelta(seconds=1)).isoformat()
        from ahsan_os.services.event_store import canonical_hash
        packet={**packet,'ciphertext':pack(plan,cloud),'fingerprint':canonical_hash(plan)}
    session.commit()
    with pytest.raises(ValueError):r.approve(session,cloud,packet,packet['fingerprint'],production_approved=True)

def test_worker_processes_only_approved_date_job(session,cloud,monkeypatch):
    import ahsan_os.worker as w
    from contextlib import contextmanager
    packet=r.prepare(session,cloud,repaired(session,cloud));session.commit()
    @contextmanager
    def local():yield session
    monkeypatch.setattr(w,'SessionLocal',local);monkeypatch.setattr(w,'get_settings',lambda:cloud)
    cloud.worker_execution_mode='normal'
    assert w.process_one_job() is False
    result=r.approve(session,cloud,packet,packet['fingerprint'],production_approved=True);session.commit()
    # Only one dashboard job is due; provider targets remain future work.
    for j in session.scalars(select(ProjectionOutbox)):
        if j.target!='dashboard':j.available_at=utc_now()+timedelta(days=1)
    session.commit()
    assert w.process_one_job() is True
    assert session.scalar(select(func.count()).select_from(ProjectionOutbox).where(ProjectionOutbox.status=='completed'))==1
