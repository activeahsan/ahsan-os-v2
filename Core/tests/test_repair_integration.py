import base64
import json
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import pytest
from sqlalchemy import select
from ahsan_os.crypto import generate_keypair
from ahsan_os.models import Event, Metric, Profile, XPLedger, Conversation, ProjectionOutbox, CoachAction
from ahsan_os.schemas import EventCreate, Interpretation, ExtractedMetric, PrivacyClass
from ahsan_os.services.event_store import create_event,canonical_hash
from ahsan_os.services.pulshealth import decode_pulshealth_batch,ingest_pulshealth_batch
from ahsan_os.services.health_observations import sleep_sessions
from ahsan_os.services.metric_resolution import resolve_metrics
from ahsan_os.services.routine import RoutinePreferences

AT=datetime(2026,10,13,14,tzinfo=timezone.utc)


def test_dashboard_receipt_explains_award_or_no_credit(session,settings):
    from ahsan_os.services.actions import execute_typed_action
    _,settings.worker_public_key=generate_keypair()
    def submit(status,index):
        return execute_typed_action(session,settings,'log',{'pillar':'learning','status':status,
            'summary':'Synthetic practice activity'},'receipt:'+str(index),True)
    assert 'No XP: planned' in submit('planned',0)['message']
    for index in range(1,7):
        assert 'XP: 10 completion' in submit('completed',index)['message']
    assert 'daily completion cap' in submit('completed',7)['message']
    assert 'no duplicate XP' in submit('completed',1)['message']


def test_sheets_reconciliation_retries_only_confirmed_job(session,settings,monkeypatch):
    from ahsan_os.services.actions import execute_typed_action,ActionConflict
    jobs=[]
    for index in range(2):
        job=ProjectionOutbox(user_id=settings.user_id,target='sheets',job_type='event_projection',
            dedupe_key='synthetic-auth:'+str(index),status='blocked',last_error='authorization_required',payload={})
        session.add(job);session.flush();jobs.append(job)
    def denied(*args):raise RuntimeError('Synthetic provider denial')
    monkeypatch.setattr('ahsan_os.connectors.google.verify_sheets_retry_access',denied)
    with pytest.raises(ActionConflict):
        execute_typed_action(session,settings,'retry_job',{'job_id':jobs[0].job_id},'retry-denied',True)
    assert jobs[0].status=='blocked'
    monkeypatch.setattr('ahsan_os.connectors.google.verify_sheets_retry_access',lambda *args:None)
    execute_typed_action(session,settings,'retry_job',{'job_id':jobs[0].job_id},'retry-verified',True)
    assert jobs[0].status=='pending' and jobs[0].last_error is None
    assert jobs[1].status=='blocked' and jobs[1].last_error=='authorization_required'


def batch(samples, *, deletions=None):
    deletions=deletions or []
    header={'schemaVersion':1,'clientVersion':'synthetic','batchID':str(uuid.uuid4()),
        'deviceID':'synthetic-iphone','type':samples[0]['type'] if samples else deletions[0]['type'],
        'reason':'manual','exportedAt':AT.timestamp()*1000,
        'sampleCount':len(samples),'deletionCount':len(deletions),'routeCount':0,'seriesCount':0,
        'aggregateCount':0,'activitySummaryCount':0,'profileCount':0}
    body='\n'.join(json.dumps(x) for x in [header,*samples,*[{'deleted':d} for d in deletions]])
    return decode_pulshealth_batch(body.encode(),content_encoding=None,protocol_header='1')


def sleep(source='Mi Fitness',hours=5+10/60,category=0):
    end=datetime(2026,10,12,20,27,tzinfo=timezone.utc)
    return {'uuid':str(uuid.uuid4()),'type':'HKCategoryTypeIdentifierSleepAnalysis','kind':'category',
            'start':(end-timedelta(hours=hours)).timestamp()*1000,'end':end.timestamp()*1000,
            'category':category,'sourceName':source}


def test_latest_in_bed_crosses_today_cutoff_without_rewriting_date(session,settings,monkeypatch):
    ingest_pulshealth_batch(session,batch([sleep()]),settings,settings.pulshealth_user_id)
    session.commit()
    from ahsan_os.services import dashboard
    actual_clock=dashboard.clock_metadata
    monkeypatch.setattr(dashboard,'clock_metadata',lambda s,c:actual_clock(s,c,AT))
    data=dashboard.today_data(session,settings)
    assert data['operational_date']=='2026-10-13'
    assert data['latest_sleep']['measurement_label']=='Time in Bed'
    assert abs(data['latest_sleep']['value']-(5+10/60))<.001
    assert data['latest_sleep']['date']=='2026-10-12'
    assert not data['latest_sleep']['stale']
    assert not any(r['name']=='sleep_duration' for r in data['metrics'])


def test_sleep_sources_do_not_sum_and_sample_replay_does_not_resurrect(session,settings):
    first= sleep(hours=6,category=3)
    second=sleep(source='Apple Watch',hours=8,category=3)
    ingest_pulshealth_batch(session,batch([first,second]),settings,settings.pulshealth_user_id)
    rows=resolve_metrics(session,settings.user_id,date(2026,10,12),date(2026,10,13))
    values=[r['value'] for r in rows if r['name']=='sleep_duration' and r['is_current']]
    assert sorted(values)==[6,8]
    ingest_pulshealth_batch(session,batch([first]),settings,settings.pulshealth_user_id)
    assert len(sleep_sessions(session,settings,AT-timedelta(days=2),AT))==2
    ingest_pulshealth_batch(session,batch([],deletions=[{'uuid':first['uuid'],'type':first['type']}]),settings,settings.pulshealth_user_id)
    ingest_pulshealth_batch(session,batch([first]),settings,settings.pulshealth_user_id)
    assert len(sleep_sessions(session,settings,AT-timedelta(days=2),AT))==1
    rows=resolve_metrics(session,settings.user_id,date(2026,10,12),date(2026,10,13))
    assert [r['value'] for r in rows if r['name']=='sleep_duration' and r['is_current']]==[8]


def test_conflicting_healthkit_identity_is_rejected(session,settings):
    first=sleep()
    ingest_pulshealth_batch(session,batch([first]),settings,settings.pulshealth_user_id)
    altered={**first,'end':first['end']+1000}
    with pytest.raises(ValueError,match='Conflicting'):
        ingest_pulshealth_batch(session,batch([altered]),settings,settings.pulshealth_user_id)


def test_state_of_mind_neutral_is_zero_and_not_a_pulse(session,settings):
    sample={'uuid':str(uuid.uuid4()),'type':'HKDataTypeIdentifierStateOfMind','kind':'stateOfMind',
        'start':AT.timestamp()*1000,'stateOfMind':{'kind':'momentaryEmotion','valence':0,
        'labels':['indifferent'],'associations':['fitness']},'sourceName':'Health'}
    ingest_pulshealth_batch(session,batch([sample]),settings,settings.pulshealth_user_id)
    row=session.scalar(select(Metric).where(Metric.metric_name=='state_of_mind_valence'))
    assert float(row.value_number)==0 and row.unit=='valence_-1_to_1'
    from ahsan_os.models import DailyPulse
    assert session.query(DailyPulse).count()==0


@pytest.mark.asyncio
async def test_owner_group_chat_cannot_trigger_private_recall(session,settings,monkeypatch):
    from ahsan_os.services.telegram import process_telegram_update
    def forbidden(*args,**kwargs):raise AssertionError('Interpreter must not run')
    monkeypatch.setattr('ahsan_os.services.telegram.AIInterpreter.interpret',forbidden)
    result=await process_telegram_update(session,settings,json.dumps({'update_id':4,'message':{
        'from':{'id':12345},'chat':{'id':-123,'type':'group'},'text':'private recall my notes'}}).encode())
    assert result['ignored'] and session.query(Event).count()==0


@pytest.mark.asyncio
async def test_telegram_completion_creates_one_event_award_and_encrypted_reply(session,settings,monkeypatch):
    from ahsan_os.services.telegram import process_telegram_update,_looks_like_recall
    from ahsan_os.services.ai import AIInterpretationResult
    _,settings.worker_public_key=generate_keypair()
    calls=0
    def fake(self,db,text,**kwargs):
        nonlocal calls
        calls+=1
        return AIInterpretationResult(Interpretation(event_type='completion.verified',intent='log',
            activity_status='completed',award_category='completion',pillar='ca_studies',
            privacy_class='non_sensitive',safe_summary=text,assistant_reply='Recorded one lecture part.',
            metrics=[ExtractedMetric(name='CA lecture parts completed',value_number=1,unit='part')]))
    monkeypatch.setattr('ahsan_os.services.telegram.AIInterpreter.interpret',fake)
    text='I completed one CA lecture part yesterday'
    assert not _looks_like_recall(text)
    assert not _looks_like_recall('Mood 6, energy 7, stress 3 yesterday')
    body=json.dumps({'update_id':401,'message':{'from':{'id':12345},'chat':{'id':12345,'type':'private'},
        'date':int(AT.timestamp()),'text':text}}).encode()
    await process_telegram_update(session,settings,body)
    await process_telegram_update(session,settings,body)
    assert calls==1 and session.query(Event).count()==1 and session.query(XPLedger).count()==1
    assert float(session.query(XPLedger).one().points)==10
    assert session.query(Metric).one().metric_name=='lecture_parts'
    assert all(not row.content and row.ciphertext for row in session.query(Conversation))
    reply=session.query(ProjectionOutbox).filter_by(target='telegram').one()
    assert reply.payload.get('reply_ciphertext') and 'text' not in reply.payload
    assert text not in json.dumps(session.query(Event).one().payload)


def test_old_private_note_search_is_not_limited_to_latest_250(session,settings):
    from ahsan_os.services.private_memory import upsert_private_document,search_private_memory
    from nacl.utils import random
    settings.private_recall_enabled=True
    settings.private_index_encryption_key=base64.urlsafe_b64encode(random(32)).decode()
    for index in range(260):
        upsert_private_document(session,settings,document_id=str(index),source='obsidian',
            document_type='journal',content='zircon unusual topic' if index==0 else 'ordinary entries',
            occurred_at=AT+timedelta(minutes=index))
    result=search_private_memory(session,settings,query='what did I write about zircon')
    assert result['results'][0]['document_id']=='0'
    assert result['metadata_scanned']==260 and not result['truncated']


def test_historical_xp_preview_never_changes_original_event(session,settings):
    from ahsan_os.services.xp_repair import preview_repair,confirm_repair
    session.add(Profile(user_id=settings.user_id));session.flush()
    event,_=create_event(session,EventCreate(source='telegram',source_event_id='legacy-completion',
        event_type='completion.verified',occurred_at_utc=AT,source_timezone='Asia/Karachi',
        operational_timezone='Asia/Karachi',privacy_class='non_sensitive',payload={'safe_summary':'Legacy completion'},confidence=1),settings)
    original=canonical_hash(event.payload)
    preview=preview_repair(session,settings)
    assert session.query(XPLedger).count()==0
    result=confirm_repair(session,settings,preview['preview_id'],[event.event_id],preview['input_hash'])
    again=confirm_repair(session,settings,preview['preview_id'],[event.event_id],preview['input_hash'])
    assert result==again and result['total_points']==10 and session.query(XPLedger).count()==1
    assert canonical_hash(event.payload)==original
