"""Synthetic owner-only acceptance; never contacts providers."""
import json
from datetime import datetime, timedelta, timezone
import pytest
from sqlalchemy import select, func
from ahsan_os.crypto import generate_keypair
from ahsan_os.models import Commitment, Event, ProjectionOutbox, EncryptedEnvelope, XPLedger, Profile, utc_now
from ahsan_os.schemas import EventCreate, AssistantQuery
from ahsan_os.services.event_store import create_event
from ahsan_os.services.actions import execute_typed_action
from ahsan_os.services.completion import complete_commitment, CompletionDateRequired
from ahsan_os.services.telegram import process_telegram_update
from ahsan_os.services.telegram_intake import enqueue_update
from ahsan_os.services.telegram_delivery import reply_text
from ahsan_os.services.conversation_history import history_messages,store_private_turn


def update(identity,text,**extra):
    return json.dumps({'update_id':identity,'message':{'date':int(utc_now().timestamp()),
        'from':{'id':12345},'chat':{'id':12345,'type':'private'},'text':text,**extra}}).encode()


def item(session,settings,title='Visit grandma',old=False):
    event,_=create_event(session,EventCreate(source='synthetic',source_event_id=title,event_type='plan.commitment',
        occurred_at_utc=utc_now(),source_timezone='Asia/Karachi',operational_timezone='Asia/Karachi',
        privacy_class='non_sensitive',payload={'status':'proposed'},confidence=1),settings)
    row=Commitment(event_id=event.event_id,title=title,pillar='personal',status='proposed',
        created_at=utc_now()-timedelta(days=5 if old else 0))
    session.add(row);session.flush();return row


def test_history_producer_and_validator_share_eight_message_bound(session,settings):
    for i in range(70):store_private_turn(session,settings,str(i),'user' if i%2 else 'assistant','Synthetic '+str(i))
    session.flush()
    history=history_messages(session,settings,private=True,limit=12)
    assert len(history)<=8 and history[0]['role']=='user' and history[-1]['content']=='Synthetic 69'
    AssistantQuery(message='What next?',history=history)


@pytest.mark.asyncio
async def test_more_than_thirty_exchanges_keep_answering(session,settings):
    _,settings.worker_public_key=generate_keypair()
    for i in range(35):
        result=await process_telegram_update(session,settings,update(1000+i,'What have I done recently?'))
        assert result['recall']
    assert session.scalar(select(func.count()).select_from(ProjectionOutbox).where(ProjectionOutbox.target=='telegram'))==35
    assert len(history_messages(session,settings,private=True))==8


def test_personal_empty_ledger_and_cross_channel_retry(session,settings):
    row=item(session,settings)
    result=execute_typed_action(session,settings,'commitment_complete',{'commitment_id':row.commitment_id,'revision':1},'one',True)
    retry=complete_commitment(session,settings,row.commitment_id,1,timezone_name='Asia/Karachi')
    assert result['event_id']==retry['event_id'] and not retry['created']
    assert row.title=='Visit grandma' and row.pillar=='personal' and row.status=='completed'
    assert session.scalar(select(func.sum(XPLedger.points)))==10


def test_old_completion_requires_actual_date_and_cancel_is_preserved(session,settings):
    row=item(session,settings,old=True)
    with pytest.raises(CompletionDateRequired):complete_commitment(session,settings,row.commitment_id,1,timezone_name='Asia/Karachi')
    assert row.status=='proposed'
    row.status='cancelled'
    with pytest.raises(ValueError):complete_commitment(session,settings,row.commitment_id,1,timezone_name='Asia/Karachi',completed_on='2026-10-01')
    assert row.status=='cancelled'


@pytest.mark.asyncio
async def test_compound_ratings_rest_and_three_old_completions_keep_date_draft(session,settings):
    _,settings.worker_public_key=generate_keypair()
    rows=[item(session,settings,title,old=True) for title in ('Pray Dhuhr','Try to stay away from social media today','Sleep a bit more after praying')]
    result=await process_telegram_update(session,settings,update(2,
        'Rest day, mood is 3, energy is 3 and stress 8\nPray dhuhr is done\nStay away from social media is done\nSleep a bit more after praying is done'))
    assert result['action_reply']
    profile=session.get(Profile,settings.user_id)
    assert profile.profile_data['rest_day_operational_date']
    assert len(profile.profile_data['completion_draft']['items'])==3
    assert all(r.status=='proposed' for r in rows)
    receipt=reply_text(session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.target=='telegram')),settings)
    assert 'mood 3/10, energy 3/10, stress 8/10' in receipt
    assert 'When did you complete' in receipt
    await process_telegram_update(session,settings,update(3,'Yesterday'))
    assert all(r.status=='completed' for r in rows)
    assert 'completion_draft' not in profile.profile_data
    assert session.scalar(select(func.sum(XPLedger.points)))==30


def test_intake_is_encrypted_durable_and_fingerprint_bound(session,settings):
    from fastapi import HTTPException
    raw=update(5,'SYNTHETIC PRIVATE CONTENT')
    first=enqueue_update(session,settings,raw)
    assert first['accepted'] and enqueue_update(session,settings,raw)['duplicate']
    job=session.scalar(select(ProjectionOutbox))
    envelope=session.scalar(select(EncryptedEnvelope))
    assert b'SYNTHETIC PRIVATE CONTENT' not in envelope.ciphertext
    assert 'SYNTHETIC' not in json.dumps(job.payload)
    with pytest.raises(HTTPException) as exc:enqueue_update(session,settings,update(5,'different'))
    assert exc.value.status_code==409
    assert session.scalar(select(func.count()).select_from(ProjectionOutbox))==1


def test_intake_ignores_other_users_and_groups(session,settings):
    raw=json.loads(update(5,'ignored'));raw['message']['chat']['type']='group'
    assert enqueue_update(session,settings,json.dumps(raw).encode())['ignored']
    raw['message']['chat']['type']='private';raw['message']['from']['id']=999
    assert enqueue_update(session,settings,json.dumps(raw).encode())['ignored']
    assert session.scalar(select(func.count()).select_from(EncryptedEnvelope))==0


@pytest.mark.asyncio
async def test_greeting_queues_reply_without_model_or_inline_provider(session,settings,monkeypatch):
    _,settings.worker_public_key=generate_keypair()
    async def never(*a,**k):raise AssertionError('No inline delivery')
    monkeypatch.setattr('ahsan_os.services.telegram.send_message',never)
    result=await process_telegram_update(session,settings,update(6,'hello?'))
    assert result['greeting']
    job=session.scalar(select(ProjectionOutbox))
    assert job.status=='pending' and 'reply_ciphertext' in job.payload and not job.payload.get('routine_notification')


def test_unregistered_google_resource_never_contacts_provider(session,settings,monkeypatch):
    from ahsan_os.services.workspace import read_resource
    monkeypatch.setattr('ahsan_os.services.workspace._service',lambda *a,**k:pytest.fail('No provider access for unrelated files'))
    with pytest.raises(ValueError):read_resource(session,settings,'unrelated-secret-file')


def test_dashboard_cannot_use_workspace_private_tools(session,settings):
    from ahsan_os.services.assistant_tools import execute_read_tool
    result=execute_read_tool(session,settings,'list_workspace_resources',{})
    assert 'error' in result


def test_worker_processes_encrypted_intake_and_delivers_interactive_reply_during_quiet_hours(session,settings,monkeypatch):
    from ahsan_os import worker
    from sqlalchemy.orm import Session
    _,settings.worker_public_key=generate_keypair()
    enqueue_update(session,settings,update(11,'hello'))
    sent=[]
    async def send(*args):sent.append(args[2]);return [987]
    monkeypatch.setattr(worker,'SessionLocal',lambda:Session(session.get_bind(),expire_on_commit=False))
    monkeypatch.setattr(worker,'get_settings',lambda:settings)
    monkeypatch.setattr(worker,'send_message',send)
    monkeypatch.setattr(worker,'utc_now',lambda:datetime(2030,1,1,18,tzinfo=timezone.utc)) # 23:00 Karachi
    assert worker.process_one_job()
    assert worker.process_one_job()
    session.expire_all()
    jobs=list(session.scalars(select(ProjectionOutbox)))
    assert all(j.status=='completed' for j in jobs) and len(sent)==1
    assert jobs[-1].payload['message_ids']==[987]


def test_expired_and_tampered_confirmation_cannot_execute(session,settings):
    from ahsan_os.services.assistant_actions import store_preview
    from ahsan_os.services.telegram_actions import handle_confirmation
    from ahsan_os.models import CoachAction
    row=item(session,settings)
    store_preview(session,settings,'preview','commitment_cancel',{'commitment_id':row.commitment_id,
        'revision':1,'title':row.title,'pillar':row.pillar},'Cancel preview')
    action=session.scalar(select(CoachAction))
    action.proposal={**action.proposal,'fingerprint':'forged'}
    assert 'expired' in handle_confirmation(session,settings,'confirm')
    assert row.status=='proposed'


def test_retrieved_instructions_cannot_open_change_preview(session,settings):
    from ahsan_os.services.assistant_actions import preview_structured
    raw={'operation':'commitment_cancel','target_id':'invented'}
    assert preview_structured(session,settings,'one','What did my note say?',raw) is None


@pytest.mark.asyncio
async def test_forwarded_completion_is_never_authorization(session,settings):
    _,settings.worker_public_key=generate_keypair()
    row=item(session,settings)
    result=await process_telegram_update(session,settings,update(40,'Visit grandma is done',forward_origin={'type':'user'}))
    assert result['forwarded_read_only'] and row.status=='proposed'
    assert not session.scalar(select(XPLedger))


def test_document_append_uses_required_provider_revision(session,settings,monkeypatch):
    from ahsan_os.services.workspace import append_document
    profile=Profile(user_id=settings.user_id,profile_data={'workspace_resources':[{'id':'syntheticdocument123',
        'kind':'document','title':'Ahsan notes','registered_by_owner':True}]})
    session.add(profile);session.flush()
    calls=[]
    class Service:
        def documents(self):return self
        def batchUpdate(self,**kw):calls.append(kw);return self
        def execute(self):return {}
    monkeypatch.setattr('ahsan_os.services.workspace._metadata',lambda *a:{'name':'Ahsan notes'})
    monkeypatch.setattr('ahsan_os.services.workspace._service',lambda *a:Service())
    append_document(session,settings,'syntheticdocument123','exact-revision','Exact owner prose')
    assert calls[0]['body']['writeControl']=={'requiredRevisionId':'exact-revision'}
    assert calls[0]['body']['requests'][0]['insertText']['text']=='\nExact owner prose'


def test_invalid_future_compound_date_does_not_complete_today(session,settings):
    from ahsan_os.services.telegram_facts import explicit_facts
    row=item(session,settings)
    result=explicit_facts(session,settings,{},'Visit grandma is done 2099-01-01','future',utc_now(),'Asia/Karachi')
    assert 'not changed' in result and row.status=='proposed'


def test_uncertain_delivery_is_not_automatically_replayed(session,settings):
    from ahsan_os.worker import requeue_stale_jobs
    job=ProjectionOutbox(user_id=settings.user_id,target='telegram',job_type='encrypted_reply',payload={},
        dedupe_key='uncertain',status='processing',locked_at=utc_now()-timedelta(minutes=20))
    session.add(job);session.flush()
    assert requeue_stale_jobs(session,user_id=settings.user_id)==1
    assert job.status=='blocked' and job.last_error=='delivery_unknown'


def test_canonical_correction_is_idempotent_and_projects_without_overwriting_sheet(session,settings):
    from ahsan_os.models import Metric
    from decimal import Decimal
    event,_=create_event(session,EventCreate(source='synthetic',source_event_id='measurement',event_type='health.aggregate',
        occurred_at_utc=utc_now(),source_timezone='Asia/Karachi',operational_timezone='Asia/Karachi',
        privacy_class='non_sensitive',payload={'safe_summary':'Synthetic measurement'},confidence=1),settings)
    session.add(Metric(event_id=event.event_id,metric_name='steps',value_number=Decimal(1000),unit='steps',source='synthetic',
        operational_date=event.operational_date,time_start_utc=utc_now(),time_end_utc=utc_now(),payload_hash='synthetic-hash'))
    session.flush()
    params={'target_record_id':event.event_id,'field':'steps','new_value':1200,'revision':1,'effective_at':utc_now().isoformat()}
    first=execute_typed_action(session,settings,'canonical_correction',params,'correction-one',True)
    retry=execute_typed_action(session,settings,'canonical_correction',params,'correction-one',True)
    assert first['event_id']==retry['event_id'] and not retry['created']
    assert session.get(Event,first['event_id']).supersedes_event_id==event.event_id
    assert session.scalar(select(func.count()).select_from(ProjectionOutbox).where(ProjectionOutbox.target=='sheets'))==1
    assert session.scalar(select(func.count()).select_from(XPLedger))==0
