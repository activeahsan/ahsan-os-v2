"""Remaining practical-plan gates use synthetic owners, not real Calendar data."""
from datetime import datetime,timedelta,timezone
import pytest
from sqlalchemy import select
from ahsan_os.crypto import generate_keypair
from ahsan_os.models import Event,Profile,ProjectionOutbox,XPLedger
from ahsan_os.schemas import EventCreate
from ahsan_os.services.event_store import create_event
from ahsan_os.services.actions import execute_typed_action
from ahsan_os.services.scoring import CATEGORY_CAPS
from ahsan_os.services.xp_repair import preview_repair,confirm_repair
from ahsan_os.services.telegram_actions import handle_commitment_reply
from ahsan_os.services.checkins import schedule_due_checkins
from ahsan_os.services.routine import RoutinePreferences
from ahsan_os.operational_time import ensure_aware
from tests.test_repair_workflows import proposal


@pytest.mark.parametrize('category,points',[('completion',10),('outcome',5),('capacity',2),('review',1)])
def test_all_categories_are_explicit_capped_and_idempotent(session,settings,category,points):
    _,settings.worker_public_key=generate_keypair()
    parameters={'pillar':'health' if category=='capacity' else 'learning','status':'completed',
                'summary':'Synthetic completed activity','award_category':category}
    if category=='capacity':parameters.update(metric='recovery_minutes',value=30)
    for index in range(7):
        result=execute_typed_action(session,settings,'log',parameters,'category:'+str(index),True)
        if index<(6 if category=='completion' else 5):
            assert f'XP: {points} {category}' in result['message']
        else:assert f'daily {category} cap' in result['message']
    assert sum(row.points for row in session.scalars(select(XPLedger)))==CATEGORY_CAPS[category]
    assert 'no duplicate XP' in execute_typed_action(session,settings,'log',parameters,'category:0',True)['message']
    assert session.query(Event).count()==7


@pytest.mark.parametrize('metric,value',[('steps',5000),('weight',70),('sleep_duration',7),('workout_minutes',0),(None,None)])
def test_capacity_rejects_passive_or_unmeasured_readings_before_writing(session,settings,metric,value):
    with pytest.raises(ValueError,match='Capacity requires'):
        execute_typed_action(session,settings,'log',{'pillar':'health','status':'completed',
            'summary':'Synthetic','award_category':'capacity','metric':metric,'value':value},'passive',True)
    assert session.query(Event).count()==0 and session.query(XPLedger).count()==0


def legacy(session,settings,identity):
    return create_event(session,EventCreate(source='telegram',source_event_id=identity,
        event_type='completion.verified',occurred_at_utc=datetime(2026,10,12,10,tzinfo=timezone.utc),
        source_timezone='Asia/Karachi',operational_timezone='Asia/Karachi',privacy_class='non_sensitive',
        payload={'safe_summary':'Synthetic historical record'}),settings)[0]


@pytest.mark.parametrize('change',['archive','revision','cancel_preview'])
def test_historical_repair_revalidates_all_evidence_before_any_award(session,settings,change):
    first=legacy(session,settings,'first');second=legacy(session,settings,'second')
    preview=preview_repair(session,settings)
    if change=='archive':
        execute_typed_action(session,settings,'archive',{'event_id':second.event_id,'revision':0},'archive',True)
    elif change=='revision':
        create_event(session,EventCreate(source='synthetic',source_event_id='replacement',
            event_type='correction.recorded',occurred_at_utc=datetime.now(timezone.utc),
            source_timezone='UTC',operational_timezone='UTC',privacy_class='non_sensitive',payload={},
            supersedes_event_id=second.event_id),settings)
    else:
        from ahsan_os.models import CoachAction
        session.get(CoachAction,preview['preview_id']).status='cancelled'
    with pytest.raises(ValueError):
        confirm_repair(session,settings,preview['preview_id'],[first.event_id,second.event_id],preview['input_hash'])
    assert session.query(XPLedger).count()==0
    if change!='cancel_preview':
        fresh=preview_repair(session,settings)
        assert [row['event_id'] for row in fresh['candidates']]==[first.event_id]


def test_commitment_receipt_reports_actual_award_and_duplicate(session,settings):
    item=proposal(session,settings,1)
    session.add(ProjectionOutbox(user_id=settings.user_id,target='telegram',job_type='reminder',
        dedupe_key='receipt-reminder',status='completed',completed_at=datetime.now(timezone.utc),
        payload={'commitment_id':item.commitment_id,'message_ids':[77]}));session.flush()
    message={'reply_to_message':{'message_id':77}}
    reply=handle_commitment_reply(session,settings,message,'Done','done','Asia/Karachi')
    assert 'XP: 10 completion' in reply and 'self-reported' in reply
    assert 'No duplicate' in handle_commitment_reply(session,settings,message,'Done','again','Asia/Karachi')
    assert session.query(XPLedger).count()==1


def test_completion_future_date_is_checked_in_owner_timezone(session,settings,monkeypatch):
    item=proposal(session,settings,1)
    session.get(Profile,settings.user_id).profile_data={'pending_completion_id':item.commitment_id}
    now=datetime(2026,10,13,12,tzinfo=timezone.utc) # 02:00 on October 14 at UTC+14.
    monkeypatch.setattr('ahsan_os.services.telegram_actions.utc_now',lambda:now)
    reply=handle_commitment_reply(session,settings,{},'2026-10-15','future','Pacific/Kiritimati')
    assert 'completion date' in reply and item.status=='proposed'
    assert session.query(XPLedger).count()==0
    reply=handle_commitment_reply(session,settings,{},'2026-10-14','today','Pacific/Kiritimati')
    event=session.get(Event,item.evidence_event_id)
    assert item.status=='completed' and ensure_aware(event.occurred_at_utc)<=now
    assert event.payload['time_precision']=='day'


def test_after_calendar_question_is_deferred_past_quiet_hours_once(session,settings):
    item=proposal(session,settings,1)
    profile=session.get(Profile,settings.user_id)
    profile.profile_data={'routine':RoutinePreferences().model_dump()}
    item.status='confirmed';item.scheduled_start_utc=datetime(2026,10,14,16,tzinfo=timezone.utc)
    item.scheduled_end_utc=datetime(2026,10,14,17,tzinfo=timezone.utc)
    assert schedule_due_checkins(session,settings,datetime(2026,10,14,17,15,tzinfo=timezone.utc))==0
    wake=datetime(2026,10,15,0,30,tzinfo=timezone.utc)
    assert schedule_due_checkins(session,settings,wake)==1
    job=session.query(ProjectionOutbox).one()
    assert job.payload['phase']=='after' and job.payload['commitment_id']==item.commitment_id
    assert schedule_due_checkins(session,settings,wake+timedelta(minutes=5))==0
    assert not any(row.payload.get('phase')=='before' for row in session.scalars(select(ProjectionOutbox)))
