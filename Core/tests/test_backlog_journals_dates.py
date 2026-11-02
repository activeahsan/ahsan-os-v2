"""New backlog behavior only. Real isolated persistence, no model/provider calls."""
from datetime import date, timedelta
from decimal import Decimal
import pytest
from sqlalchemy import select, func
from ahsan_os.models import Event, XPLedger, CoachAction, Commitment, ProjectionOutbox, utc_now
from ahsan_os.schemas import EventCreate
from ahsan_os.services import chatgpt_gateway as gateway
from ahsan_os.services import date_reattribution as repair
from ahsan_os.services.event_store import create_event
from ahsan_os.services.journals import read, registry
from ahsan_os.services.conversation_history import store_private_turn
from ahsan_os.services.permissions import save_policy
from ahsan_os.vault_models import VaultRevision
from test_conversational_notes import cloud
from test_postgres_repair import pg_engine


def prepare(session, settings, op, p, key='journal-test-001'):
    return gateway.prepare(session,settings,{'request_id':key,'items':[{'operation':op,'parameters':p}]})


def confirm(session, settings, p):
    return gateway.confirm(session,settings,p['action_id'],p['fingerprint'])


def saved(session, cloud):
    p=prepare(session,cloud,'journal_save',{'on':'2026-10-17','text':'I bought six books.\nOther prose stays.','approved_summary':'Bought books, not read yet.'})
    session.commit()
    result=confirm(session,cloud,p);session.commit()
    return p,result['result']['results'][0]


def test_journal_exact_components_encrypted_readback_and_retry(session,cloud):
    p,result=saved(session,cloud)
    identity=result['journal_id']
    assert result['state']=='saved_online' and result['device_state']=='download_not_verified'
    assert read(session,cloud,identity)['content']=='I bought six books.\nOther prose stays.'
    assert read(session,cloud,identity,'summary')['content']=='Bought books, not read yet.'
    assert '/2026-10-17/' in read(session,cloud,identity)['path']
    assert confirm(session,cloud,p)['result']['results'][0]==result
    assert session.scalar(select(func.count()).select_from(VaultRevision))==2
    assert session.scalar(select(func.count()).select_from(Event))==0
    assert session.scalar(select(func.count()).select_from(XPLedger))==0
    assert session.scalar(select(func.count()).select_from(Commitment))==0
    assert 'six books' not in str(session.get(CoachAction,identity).proposal)


def test_edit_preserves_original_and_summary_and_prose(session,cloud):
    _,result=saved(session,cloud);identity=result['journal_id']
    p=prepare(session,cloud,'journal_edit',{'journal_id':identity,'component':'original',
        'expected_revision':1,'find':'six books','replace':'five books'},'edit-journal-001')
    session.commit();confirm(session,cloud,p);session.commit()
    assert read(session,cloud,identity)['content']=='I bought five books.\nOther prose stays.'
    assert read(session,cloud,identity,revision=1)['content'].startswith('I bought six books.')
    assert read(session,cloud,identity,'summary')['revision']==1
    assert confirm(session,cloud,p)['state']=='completed'
    assert session.scalar(select(func.count()).select_from(XPLedger))==0


def test_stale_edit_atomic_compound_rollback(session,cloud):
    _,result=saved(session,cloud);identity=result['journal_id']
    raw={'journal_id':identity,'component':'original','expected_revision':1,'find':'six books','replace':'five books'}
    p=gateway.prepare(session,cloud,{'request_id':'compound-stale-001','items':[
        {'operation':'dated_context','parameters':{'on':'2026-10-17','text':'The fair involved walking.'}},
        {'operation':'journal_edit','parameters':raw}]})
    q=prepare(session,cloud,'journal_edit',{**raw,'replace':'seven books'},'edit-other-001')
    session.commit();confirm(session,cloud,q);session.commit()
    with pytest.raises(ValueError,match='revision changed'):confirm(session,cloud,p)
    session.rollback()
    assert session.scalar(select(func.count()).select_from(Event).where(Event.event_type=='context.statement'))==0
    assert read(session,cloud,identity)['content'].startswith('I bought seven books.')


def test_quoted_original_and_dated_context_preserve_source(session,cloud):
    from ahsan_os.models import Conversation
    store_private_turn(session,cloud,'original-journal-001','user','Exact quote\nwith new lines.')
    session.commit();source=session.scalar(select(Conversation))
    p=prepare(session,cloud,'journal_save',{'on':'2026-10-17','message_id':source.conversation_id})
    session.commit();result=confirm(session,cloud,p)['result']['results'][0];session.commit()
    assert read(session,cloud,result['journal_id'])['content']=='Exact quote\nwith new lines.'
    assert read(session,cloud,result['journal_id'])['source_message_id']==source.conversation_id
    q=prepare(session,cloud,'dated_context',{'on':'2026-10-17','text':'Walking was at the fair.',
        'journal_id':result['journal_id']},'dated-context-001')
    session.commit();out=confirm(session,cloud,q);session.commit()
    event=session.get(Event,out['result']['results'][0]['event_id'])
    assert event.payload['context_date']=='2026-10-17' and event.payload['journal_id']==result['journal_id']
    assert event.payload['qualifier']=='self_reported'
    assert out['deliveries'][0]['state']=='pending'
    assert session.scalar(select(func.count()).select_from(XPLedger))==0


@pytest.mark.parametrize('case',['foreign','expired','revoked','altered','ambiguous'])
def test_journal_guards(session,cloud,case):
    _,result=saved(session,cloud);identity=result['journal_id']
    raw={'journal_id':identity,'component':'original','expected_revision':1,'find':'six books','replace':'five books'}
    if case=='ambiguous':
        with pytest.raises(ValueError):prepare(session,cloud,'journal_edit',{**raw,'find':'missing'})
        return
    p=prepare(session,cloud,'journal_edit',raw,'edit-guard-001');session.commit()
    if case=='foreign':cloud=cloud.model_copy(update={'user_id':'foreign'})
    if case=='expired':
        row=session.get(CoachAction,p['action_id']);row.proposal={**row.proposal,'expires_at':(utc_now()-timedelta(seconds=1)).isoformat()}
    if case=='revoked':save_policy(session,cloud,{'note_changes':False},1)
    if case=='altered':p['fingerprint']='0'*64
    session.commit()
    with pytest.raises(ValueError):confirm(session,cloud,p)
    assert session.scalar(select(func.count()).select_from(VaultRevision))==2


def test_missing_summary_and_foreign_context_fail_without_writes(session,cloud):
    p=prepare(session,cloud,'journal_save',{'on':'2026-10-17','text':'Original only.'})
    session.commit();result=confirm(session,cloud,p)['result']['results'][0];session.commit()
    with pytest.raises(ValueError):read(session,cloud,result['journal_id'],'summary')
    with pytest.raises(ValueError):prepare(session,cloud,'dated_context',{'on':'2026-10-17','text':'A context','event_ids':['foreign-id']},'bad-context-001')
    assert session.scalar(select(func.count()).select_from(Event))==0


def event_for_repair(session,settings,index=0):
    identity=list(repair.DATE_REPAIR_TARGETS)[index]
    target=repair.DATE_REPAIR_TARGETS[identity]
    event=Event(event_id=identity,user_id=settings.user_id,source='dashboard_command',source_event_id='synthetic-date-'+identity,
        event_type='completion.personal',occurred_at_utc=utc_now(),source_timezone='Asia/Karachi',
        operational_timezone='Asia/Karachi',privacy_class='non_sensitive',time_policy_version=2,
        operational_date=date.fromisoformat(target)+timedelta(days=1),
        payload={'status':'completed','evidence':'Owner report','summary':'Synthetic activity'})
    session.add(event);session.flush()
    award=XPLedger(event_id=identity,scoring_version=repair.SCORING_VERSION,category='completion',points=Decimal(10),
        reason='verified completion',evidence={'event_id':identity},operational_date=event.operational_date)
    session.add(award)
    session.commit();return event,target,award


def test_repair_moves_existing_award_not_occurrence_or_count(session,settings):
    event,target,award=event_for_repair(session,settings)
    original_instant=event.occurred_at_utc;award_id=award.xp_id
    p=repair.prepare(session,settings,{event.event_id:target})
    assert not list(session.new) and not list(session.dirty)
    settings.worker_execution_mode='observe'
    result=repair.apply(session,settings,p,approved_fingerprint=p['fingerprint'],verified_backup_digest='a'*64,production_approved=True)
    session.commit()
    assert event.operational_date==date.fromisoformat(target) and award.operational_date==event.operational_date
    from ahsan_os.operational_time import ensure_aware
    assert award.xp_id==award_id and award.points==Decimal('10') and ensure_aware(event.occurred_at_utc)==ensure_aware(original_instant)
    assert session.scalar(select(func.count()).select_from(Event))==1
    assert session.scalar(select(func.count()).select_from(XPLedger))==1
    assert repair.apply(session,settings,p,approved_fingerprint=p['fingerprint'],verified_backup_digest='a'*64,production_approved=True)==result
    assert result['projections']=='held_pending_separate_review'


@pytest.mark.parametrize('case',['unapproved','normal','digest','changed','expired','foreign','cap'])
def test_repair_drift_and_approval_guards(session,settings,case):
    event,target,award=event_for_repair(session,settings)
    p=repair.prepare(session,settings,{event.event_id:target});settings.worker_execution_mode='observe'
    kwargs={'approved_fingerprint':p['fingerprint'],'verified_backup_digest':'a'*64,'production_approved':True}
    if case=='unapproved':kwargs['production_approved']=False
    if case=='normal':settings.worker_execution_mode='normal'
    if case=='digest':kwargs['approved_fingerprint']='0'*64
    if case=='changed':event.payload={**event.payload,'summary':'Changed'};session.commit()
    if case=='foreign':settings=settings.model_copy(update={'user_id':'foreign'})
    if case=='expired':
        plan=gateway.unpack(p['ciphertext'],settings);plan['expires_at']=(utc_now()-timedelta(seconds=1)).isoformat()
        p={'ciphertext':gateway.pack(plan,settings),'fingerprint':repair.canonical_hash(plan)};kwargs['approved_fingerprint']=p['fingerprint']
    if case=='cap':
        other,_=create_event(session,EventCreate(source='manual',source_event_id='cap-fixture',event_type='note',
            occurred_at_utc=utc_now(),source_timezone='UTC',operational_timezone='Asia/Karachi',privacy_class='non_sensitive',payload={}),settings)
        session.add(XPLedger(event_id=other.event_id,category='completion',scoring_version=repair.SCORING_VERSION,
            points=Decimal(60),reason='existing',evidence={},operational_date=date.fromisoformat(target)));session.commit()
    with pytest.raises(ValueError):repair.apply(session,settings,p,**kwargs)
    session.rollback();session.refresh(event);session.refresh(award)
    assert event.operational_date==date.fromisoformat(target)+timedelta(days=1)
    assert award.operational_date==event.operational_date


def test_pg_concurrent_journal_confirmation_one_original(pg_engine,cloud):
    from sqlalchemy.orm import Session
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    with Session(pg_engine) as db:
        p=prepare(db,cloud,'journal_save',{'on':'2026-10-17','text':'Concurrent exact original.'})
        db.commit()
    barrier=Barrier(2)
    def apply(_):
        with Session(pg_engine) as db:
            barrier.wait();value=confirm(db,cloud,p);db.commit();return value['state']
    with ThreadPoolExecutor(max_workers=2) as pool:assert list(pool.map(apply,range(2)))==['completed','completed']
    with Session(pg_engine) as db:
        assert db.scalar(select(func.count()).select_from(VaultRevision))==1
        assert db.scalar(select(func.count()).select_from(XPLedger))==0
        assert db.scalar(select(func.count()).select_from(CoachAction).where(CoachAction.action_type=='journal_record'))==1


def test_pg_date_repair_retries_preserve_one_award(pg_engine,settings):
    from sqlalchemy.orm import Session
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    with Session(pg_engine) as db:
        event,target,award=event_for_repair(db,settings)
        p=repair.prepare(db,settings,{event.event_id:target});db.commit()
    settings.worker_execution_mode='observe';barrier=Barrier(2)
    def apply(_):
        with Session(pg_engine) as db:
            barrier.wait()
            result=repair.apply(db,settings,p,approved_fingerprint=p['fingerprint'],verified_backup_digest='a'*64,production_approved=True)
            db.commit();return result['state']
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(apply,range(2)))==['canonical_attribution_corrected']*2
    with Session(pg_engine) as db:
        assert db.scalar(select(func.count()).select_from(XPLedger))==1
        assert db.scalar(select(func.sum(XPLedger.points)))==10
        assert db.scalar(select(func.count()).select_from(CoachAction).where(CoachAction.action_type=='date_reattribution'))==1


def test_new_read_routes_authenticated_and_no_repair_apply(session,cloud):
    from fastapi.testclient import TestClient
    from ahsan_os.api import app,get_session,get_settings
    _,result=saved(session,cloud)
    for index in range(4):event_for_repair(session,cloud,index)
    cloud.chatgpt_connector_enabled=True
    app.dependency_overrides[get_session]=lambda:session
    app.dependency_overrides[get_settings]=lambda:cloud
    try:
        with TestClient(app) as client:
            headers={'Authorization':'Bearer '+cloud.core_service_secret}
            assert client.get('/v1/system/date-repair-manifest').status_code==401
            response=client.get('/v1/system/date-repair-manifest',headers=headers)
            assert response.status_code==200 and response.json()['counts']=={'events':4,'existing_awards':4}
            assert not response.json()['applied'] and not response.json()['approved']
            assert session.scalar(select(func.count()).select_from(CoachAction).where(CoachAction.action_type=='date_reattribution'))==0
            value=client.post('/v1/chatgpt/read',headers=headers,json={'name':'journal_read',
                'arguments':{'journal_id':result['journal_id']}})
            assert value.status_code==200 and value.json()['content'].startswith('I bought six books.')
            assert client.post('/v1/system/date-repair-manifest',headers=headers).status_code==405
    finally:app.dependency_overrides.clear()


def test_journal_current_device_ack_separate_from_online(session,cloud):
    from ahsan_os.vault_models import CloudVault,VaultDevice
    _,result=saved(session,cloud);identity=result['journal_id']
    vault=session.scalar(select(CloudVault))
    device=VaultDevice(vault_id=vault.vault_id,token_hash='a'*64,label='Synthetic phone',acknowledged_cursor=0)
    session.add(device);session.commit()
    assert read(session,cloud,identity)['devices'][0]['state']=='download_not_verified'
    device.acknowledged_cursor=vault.sequence;session.commit()
    assert read(session,cloud,identity)['devices'][0]['state']=='download_acknowledged'
    assert result['device_state']=='download_not_verified'  # immutable original receipt


def test_summary_failure_rolls_back_original_and_registry(session,cloud,monkeypatch):
    from ahsan_os.services import journals
    original=journals.mutate
    def fail_summary(db,vault,device,request,settings,**kwargs):
        if request.path and request.path.endswith('-summary.md'):raise ValueError('Synthetic storage failure')
        return original(db,vault,device,request,settings,**kwargs)
    monkeypatch.setattr(journals,'mutate',fail_summary)
    p=prepare(session,cloud,'journal_save',{'on':'2026-10-17','text':'Exact original.','approved_summary':'Separate summary.'})
    session.commit()
    with pytest.raises(ValueError,match='storage failure'):confirm(session,cloud,p)
    session.rollback()
    assert session.scalar(select(func.count()).select_from(VaultRevision))==0
    assert session.scalar(select(func.count()).select_from(CoachAction).where(CoachAction.action_type=='journal_record'))==0
    assert session.get(CoachAction,p['action_id']).status=='proposed'


def test_repair_does_not_rewrite_published_report_or_queue(session,settings):
    from ahsan_os.models import ReportPeriod
    from ahsan_os.services.event_store import queue_projection,canonical_hash
    event,target,award=event_for_repair(session,settings)
    report=ReportPeriod(user_id=settings.user_id,period_type='weekly',period_start=date(2026,10,11),
        period_end=date(2026,10,17),operational_timezone='Asia/Karachi',state='published',
        input_snapshot={'recorded_total':10,'old_date':str(event.operational_date)},snapshot_hash='frozen-evidence')
    session.add(report)
    job=queue_projection(session,event_id=event.event_id,target='obsidian',job_type='event',
        payload={'event_id':event.event_id},dedupe_key='held-date-projection')
    session.commit()
    frozen=canonical_hash(report.input_snapshot);before=(job.status,job.attempts,job.payload)
    p=repair.prepare(session,settings,{event.event_id:target});settings.worker_execution_mode='observe'
    repair.apply(session,settings,p,approved_fingerprint=p['fingerprint'],verified_backup_digest='a'*64,production_approved=True)
    session.commit()
    assert canonical_hash(report.input_snapshot)==frozen and report.snapshot_hash=='frozen-evidence'
    assert (job.status,job.attempts,job.payload)==before
    from ahsan_os.services.worker_recovery import classify
    assert classify(job)=='requires_review'


def test_long_original_and_summary_do_not_share_legacy_combined_limit(session,cloud):
    original='Original '+('x'*19950)
    summary='Summary '+('y'*5490)
    assert len(original+summary)>20000
    p=prepare(session,cloud,'journal_save',{'on':'2026-10-17','text':original,'approved_summary':summary})
    session.commit();result=confirm(session,cloud,p)['result']['results'][0];session.commit()
    assert read(session,cloud,result['journal_id'])['content']==original
    assert read(session,cloud,result['journal_id'],'summary')['content']==summary
    assert session.scalar(select(func.count()).select_from(Event))==0


def test_journal_read_foreign_and_device_restricted_text_excluded(session,cloud,monkeypatch):
    _,result=saved(session,cloud)
    with pytest.raises(ValueError):read(session,cloud.model_copy(update={'user_id':'foreign'}),result['journal_id'])
    from ahsan_os.services import journals
    from types import SimpleNamespace
    monkeypatch.setattr(journals,'private_journal_privacy',lambda _:SimpleNamespace(value='local_only'))
    with pytest.raises(ValueError,match='local storage'):read(session,cloud,result['journal_id'])


def test_repair_cli_requires_explicit_approval_before_database_access(monkeypatch):
    monkeypatch.setattr('sys.argv',['date_reattribution','--manifest','not-read.json','--fingerprint','x','--verified-backup-digest','a'*64])
    with pytest.raises(SystemExit) as error:repair.main()
    assert error.value.code==2


def test_pg_repair_refreshes_cached_ledger_after_intervening_write(pg_engine,settings):
    from sqlalchemy.orm import Session
    with Session(pg_engine,expire_on_commit=False) as db:
        event,target,award=event_for_repair(db,settings)
        p=repair.prepare(db,settings,{event.event_id:target});db.commit()
        with Session(pg_engine) as other:
            other.get(XPLedger,award.xp_id).points=Decimal(9);other.commit()
        assert award.points==10  # deliberately stale identity map, not current DB truth
        settings.worker_execution_mode='observe'
        with pytest.raises(ValueError,match='changed'):
            repair.apply(db,settings,p,approved_fingerprint=p['fingerprint'],verified_backup_digest='a'*64,production_approved=True)
        db.rollback()
        assert db.get(Event,event.event_id).operational_date==date.fromisoformat(target)+timedelta(days=1)
