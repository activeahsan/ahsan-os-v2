import base64
from datetime import datetime, timedelta, timezone
import pytest
from sqlalchemy import select
from ahsan_os.models import Commitment, Conversation, Profile, ProjectionOutbox, Event
from ahsan_os.schemas import EventCreate, Interpretation
from ahsan_os.services.event_store import create_event
from ahsan_os.services.checkins import schedule_due_checkins
from ahsan_os.services.telegram_delivery import reply_text
from ahsan_os.services.telegram_actions import handle_commitment_reply, preview_action, handle_confirmation
from ahsan_os.services.routine import RoutinePreferences


def test_rest_day_recognition_does_not_turn_plans_or_questions_into_state():
    from ahsan_os.services.routine import explicit_rest_day
    for text in ['Rest day','Today is a rest day.','I rested today','I’m taking a rest day today']:
        assert explicit_rest_day(text) is True
    assert explicit_rest_day('today is not a rest day') is False
    for text in ['Tomorrow is a rest day','Was today a rest day?','Yesterday was a rest day','Someone said rest day']:
        assert explicit_rest_day(text) is None


@pytest.mark.asyncio
async def test_rest_day_reply_is_encrypted_idempotent_and_awards_no_xp(session,settings,monkeypatch):
    import json
    from ahsan_os.crypto import generate_keypair
    from ahsan_os.models import XPLedger
    from ahsan_os.services.telegram import process_telegram_update
    _,settings.worker_public_key=generate_keypair()
    def no_model(*args,**kwargs):raise AssertionError('A simple rest-day statement must not spend on AI')
    monkeypatch.setattr('ahsan_os.services.telegram.AIInterpreter.interpret',no_model)
    update=json.dumps({'update_id':9901,'message':{'date':int(datetime(2026,10,14,10,tzinfo=timezone.utc).timestamp()),
        'from':{'id':12345},'chat':{'id':12345,'type':'private'},'text':'Today is a rest day'}}).encode()
    assert (await process_telegram_update(session,settings,update))['rest_day_saved']
    assert (await process_telegram_update(session,settings,update))['duplicate']
    assert session.get(Profile,settings.user_id).profile_data['rest_day_operational_date']=='2026-10-14'
    assert session.query(XPLedger).count()==0
    assert all(row.content=='' and row.ciphertext for row in session.query(Conversation))


def test_rest_day_reminders_only_offer_optional_missing_ratings(session,settings):
    item=proposal(session,settings,1)
    profile=session.get(Profile,settings.user_id)
    profile.profile_data={'routine':RoutinePreferences().model_dump(),'rest_day_operational_date':'2026-10-14'}
    # Current reporting day starts at 06:00 Karachi, so morning at 06:30 is day 14.
    assert schedule_due_checkins(session,settings,datetime(2026,10,14,1,30,tzinfo=timezone.utc))==0
    assert schedule_due_checkins(session,settings,datetime(2026,10,14,15,35,tzinfo=timezone.utc))==1
    job=session.query(ProjectionOutbox).one()
    text=reply_text(job,settings)
    assert 'Rest day already noted' in text and 'What got done' not in text and item.title not in text
    assert job.payload['review_commitment_ids']==[] and item.status=='proposed'
    assert job.payload['rest_day_optional']


def test_morning_checkin_with_saved_cleanup_does_not_shadow_sleep_state(session,settings):
    proposal(session,settings,1)
    profile=session.get(Profile,settings.user_id)
    profile.profile_data={'routine':RoutinePreferences().model_dump()}
    assert schedule_due_checkins(session,settings,datetime(2026,10,14,1,30,tzinfo=timezone.utc))==2
    jobs=list(session.scalars(select(ProjectionOutbox)))
    morning=next(row for row in jobs if row.payload.get('checkin_kind')=='morning')
    assert 'one priority' in reply_text(morning,settings)


def test_rest_day_cancels_already_queued_completion_nag_without_delivery(session,settings,monkeypatch):
    from ahsan_os import worker
    from sqlalchemy.orm import Session
    from ahsan_os.models import utc_now
    session.add(Profile(user_id=settings.user_id,operational_timezone='Asia/Karachi',
        profile_data={'routine':RoutinePreferences().model_dump(),'rest_day_operational_date':'2026-10-14'}))
    job=ProjectionOutbox(user_id=settings.user_id,target='telegram',job_type='adaptive_checkin',
        dedupe_key='synthetic-old-evening',payload={'chat_id':12345,'text':'What got done?',
            'routine_notification':True,'checkin_kind':'evening'},available_at=datetime(2026,10,14,15,tzinfo=timezone.utc))
    session.add(job);session.commit();identity=job.job_id
    monkeypatch.setattr(worker,'SessionLocal',lambda:Session(session.get_bind()))
    monkeypatch.setattr(worker,'get_settings',lambda:settings)
    monkeypatch.setattr(worker,'utc_now',lambda:datetime(2026,10,14,15,35,tzinfo=timezone.utc))
    async def no_delivery(*args):raise AssertionError('Rest-day completion nags must not be delivered')
    monkeypatch.setattr(worker,'send_message',no_delivery)
    assert worker.process_one_job()
    session.expire_all()
    assert session.get(ProjectionOutbox,identity).status=='cancelled'


def proposal(session,settings,index):
    event,_=create_event(session,EventCreate(source='synthetic',source_event_id='proposal:'+str(index),
        event_type='plan.commitment',occurred_at_utc=datetime.now(timezone.utc),source_timezone='Asia/Karachi',
        operational_timezone='Asia/Karachi',privacy_class='non_sensitive',payload={},confidence=1),settings)
    row=Commitment(event_id=event.event_id,title='Synthetic item '+str(index),pillar='personal',status='proposed')
    session.add(row);session.flush();return row


def test_cleanup_three_per_round_and_later_is_not_calendar_change(session,settings):
    items=[proposal(session,settings,i) for i in range(9)]
    profile=session.get(Profile,settings.user_id)
    profile.profile_data={'routine':RoutinePreferences().model_dump()}
    now=datetime(2026,10,14,7,tzinfo=timezone.utc)
    assert schedule_due_checkins(session,settings,now)==1
    job=session.query(ProjectionOutbox).one()
    assert len(job.payload['review_commitment_ids'])==3
    assert 'text' not in job.payload and 'Synthetic item' in reply_text(job,settings)
    assert schedule_due_checkins(session,settings,now)==0
    job.status='completed';job.completed_at=datetime.now(timezone.utc);job.payload={**job.payload,'message_ids':[456]}
    for item in items[:3]:
        reply=handle_commitment_reply(session,settings,{'reply_to_message':{'message_id':456}},
            'Later '+item.title,'later:'+item.commitment_id,'Asia/Karachi')
        assert 'tomorrow' in reply and item.status=='proposed'
    assert schedule_due_checkins(session,settings,now)==1
    session.flush()
    rounds=list(session.scalars(select(ProjectionOutbox).order_by(ProjectionOutbox.created_at)))
    assert set(rounds[-1].payload['review_commitment_ids']).isdisjoint(rounds[0].payload['review_commitment_ids'])
    assert not any(j.target=='calendar' for j in rounds)


def test_generic_completion_is_not_bound_to_unrelated_reminder(session,settings):
    item=proposal(session,settings,1)
    session.add(ProjectionOutbox(user_id=settings.user_id,target='telegram',job_type='reminder',
        dedupe_key='old-reminder',status='completed',completed_at=datetime.now(timezone.utc),
        payload={'commitment_id':item.commitment_id,'message_ids':[45]}));session.flush()
    assert handle_commitment_reply(session,settings,{},'Completed one lecture part','new-completion','Asia/Karachi') is None
    assert item.status=='proposed'


def test_undo_is_previewed_and_reversible_not_permanent(session,settings):
    event,_=create_event(session,EventCreate(source='telegram',source_event_id='synthetic-completed',
        event_type='completion.verified',occurred_at_utc=datetime.now(timezone.utc),source_timezone='Asia/Karachi',
        operational_timezone='Asia/Karachi',privacy_class='non_sensitive',
        payload={'status':'completed','evidence':'synthetic'},confidence=1),settings)
    action,message=preview_action(session,settings,'undo-preview',Interpretation(event_type='correction.requested',
        intent='action',requested_action='undo_last_log',privacy_class='sensitive',safe_summary='',assistant_reply='Preparing preview.'))
    from ahsan_os.services.lifecycle import archived_ids
    assert 'Undo preview' in message and event.event_id not in archived_ids(session,settings.user_id)
    assert handle_confirmation(session,settings,'confirm')
    assert event.event_id in archived_ids(session,settings.user_id)
    assert session.get(Event,event.event_id) is not None


def test_local_only_turn_never_enters_authorized_cloud_history(session,settings):
    from ahsan_os.crypto import generate_keypair, unseal
    private,settings.worker_public_key=generate_keypair()
    from ahsan_os.services.conversation_history import history_messages,store_private_turn
    event,_=create_event(session,EventCreate(source='synthetic',source_event_id='local-only',
        event_type='reflection.logged',occurred_at_utc=datetime.now(timezone.utc),source_timezone='Asia/Karachi',
        operational_timezone='Asia/Karachi',privacy_class='local_only',payload={},confidence=1),settings)
    store_private_turn(session,settings,'local-only','user','Synthetic private prose',event.event_id)
    session.flush()
    assert history_messages(session,settings,private=True)==[]
    assert session.query(Conversation).one().privacy_class=='local_only'
    assert unseal(session.query(Conversation).one().ciphertext,private)==b'Synthetic private prose'


def test_rolling_release_encryption_is_owner_scoped(session,settings):
    from ahsan_os.services.conversation_history import encrypt_legacy_turns
    session.add_all([Conversation(user_id=settings.user_id,source='telegram',source_event_id='legacy-owner',
        role='user',content='Synthetic legacy content',privacy_class='non_sensitive'),
        Conversation(user_id='synthetic-other-owner',source='telegram',source_event_id='legacy-other',
        role='user',content='Synthetic other owner',privacy_class='non_sensitive')]);session.flush()
    assert encrypt_legacy_turns(session,settings)==1
    owner=session.scalar(select(Conversation).where(Conversation.user_id==settings.user_id))
    assert owner.content=='' and owner.ciphertext
    other=session.scalar(select(Conversation).where(Conversation.user_id=='synthetic-other-owner'))
    assert other.content=='Synthetic other owner'


def test_budget_fallback_distinguishes_completed_activity_from_plan():
    from ahsan_os.services.ai import degraded_interpretation
    assert degraded_interpretation('I completed 1 CA lecture part').activity_status=='completed'
    for text in ['I will complete 1 lecture part','Have I completed it?','I completed nothing, I did not study']:
        assert degraded_interpretation(text).activity_status is None


def test_retrieved_or_model_invented_completion_cannot_award_xp():
    from ahsan_os.services.telegram import _activity_payload
    result=Interpretation(event_type='completion.verified',intent='log',activity_status='completed',
        award_category='completion',privacy_class='sensitive',safe_summary='Synthetic',assistant_reply='Done')
    assert _activity_payload(result,'Thanks for the information')=={}
    assert result.event_type=='activity.logged' and result.award_category is None


def test_narrative_is_revision_bound_and_useful_without_ai():
    from types import SimpleNamespace
    from ahsan_os.services.report_narrative import narrative_for_revision
    revision=SimpleNamespace(revision_id='synthetic-revision',content={
        'period':{'start':'2026-10-05','end':'2026-10-11'},
        'summary':{'xp_total':0,'pulse_coverage_days':0},'metrics':{},'coverage':{}})
    first=narrative_for_revision(revision)
    again=narrative_for_revision(revision)
    assert 350<=first['word_count']<=500
    assert first==again and first['revision_id']=='synthetic-revision'
    assert 'rest day' in first['text'] and 'Two next steps' in first['text']


def test_restart_does_not_blindly_resend_unknown_telegram_delivery(session,settings):
    from ahsan_os.worker import requeue_stale_jobs
    row=ProjectionOutbox(user_id=settings.user_id,target='telegram',job_type='encrypted_reply',
        dedupe_key='synthetic-unknown',status='processing',locked_at=datetime.now(timezone.utc)-timedelta(minutes=20),payload={})
    session.add(row);session.flush()
    assert requeue_stale_jobs(session,user_id=settings.user_id)==1
    assert row.status=='blocked' and row.last_error=='delivery_unknown'


@pytest.mark.asyncio
async def test_unknown_telegram_ack_is_not_an_automatic_duplicate(session,settings,monkeypatch):
    import httpx
    from ahsan_os.services.telegram import send_message,TelegramDeliveryUnknown
    async def unavailable(*args,**kwargs):raise httpx.ReadTimeout('Synthetic timeout')
    monkeypatch.setattr('ahsan_os.services.telegram.telegram_api',unavailable)
    with pytest.raises(TelegramDeliveryUnknown):await send_message(settings,12345,'Synthetic reply')
