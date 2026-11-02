from datetime import datetime, timezone, timedelta
from sqlalchemy import select
from ahsan_os.models import ProjectionOutbox
from ahsan_os.schemas import DailyPulseIn
from ahsan_os.services.behavioral import record_daily_pulse
from ahsan_os.services.checkins import schedule_due_checkins
from ahsan_os.services.telegram_delivery import reply_text
from ahsan_os.services.notification_preflight import refresh
from ahsan_os.services.pulse_prompts import pulse_from_reply
from ahsan_os.services.pulse_state import effective_pulse

NOW=datetime(2026,10,16,1,5,tzinfo=timezone.utc)


def morning(session,settings):
    settings.calendar_day_effective_at=datetime(2026,10,15,19,tzinfo=timezone.utc)
    schedule_due_checkins(session,settings,NOW)
    return session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.payload['checkin_kind'].as_string()=='morning'))


def test_morning_asks_for_missing_pulse_fields_and_keeps_day_binding(session,settings):
    job=morning(session,settings)
    assert job.payload['pulse_fields']==['mood','energy','stress']
    assert job.payload['pulse_date']=='2026-10-16'
    assert 'mood, energy, stress from 0–10' in reply_text(job,settings)
    assert 'priority today' in reply_text(job,settings)
    job.status='completed';job.payload={**job.payload,'message_ids':[700]};session.flush()
    later=NOW+timedelta(days=1)
    pulse,question=pulse_from_reply(session,settings,{'reply_to_message':{'message_id':700}},'7 6 3',
        'synthetic-pulse',later,'Asia/Karachi',None)
    assert question is None and pulse.intended_date.isoformat()=='2026-10-16'
    record_daily_pulse(session,pulse,settings)
    actual=effective_pulse(session,settings.user_id,pulse.intended_date)
    assert (actual.mood,actual.energy,actual.stress)==(7,6,3)


def test_morning_does_not_request_answered_fields(session,settings):
    settings.calendar_day_effective_at=datetime(2026,10,15,19,tzinfo=timezone.utc)
    record_daily_pulse(session,DailyPulseIn(source_event_id='synthetic-early-rating',occurred_at=NOW-timedelta(minutes=20),
        source_timezone='Asia/Karachi',mood=0,energy=6),settings)
    job=morning(session,settings)
    assert job.payload['pulse_fields']==['stress']
    assert 'If useful, reply with stress' in reply_text(job,settings)
    assert 'mood, energy' not in reply_text(job,settings)


def test_dashboard_answer_before_morning_delivery_removes_stale_question(session,settings):
    job=morning(session,settings)
    record_daily_pulse(session,DailyPulseIn(source_event_id='synthetic-dashboard-rating',occurred_at=NOW,
        source_timezone='Asia/Karachi',mood=7,energy=6,stress=3),settings)
    assert refresh(session,settings,job,NOW) is None
    assert job.payload['pulse_fields']==[]
    assert 'reply with' not in reply_text(job,settings)
    assert 'priority today' in reply_text(job,settings)


def test_today_explains_unanswered_ratings_without_copying_yesterday(session,settings,monkeypatch):
    from ahsan_os.services import dashboard
    settings.calendar_day_effective_at=datetime(2026,10,15,19,tzinfo=timezone.utc)
    record_daily_pulse(session,DailyPulseIn(source_event_id='synthetic-yesterday',occurred_at=NOW-timedelta(days=1),
        source_timezone='Asia/Karachi',mood=7,energy=6,stress=3),settings)
    monkeypatch.setattr(dashboard,'clock_metadata',lambda *a,**k:{'operational_date':'2026-10-16',
        'timezone':'Asia/Karachi','server_now_utc':NOW.isoformat(),'next_boundary_utc':'2026-10-16T19:00:00+00:00',
        'time_policy_version':2})
    result=dashboard.today_data(session,settings)
    assert result['daily_pulse'] is None
    assert 'optional self-reports, not band measurements' in result['daily_context']
    assert '2026-10-15' in result['daily_context']
    assert 'not copied into today' in result['daily_context']
