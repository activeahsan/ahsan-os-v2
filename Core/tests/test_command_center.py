from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi import HTTPException

from ahsan_os.api import commands, daily_pulse, _dashboard_view
from ahsan_os.models import Event, Metric, XPLedger
from ahsan_os.schemas import CommandRequest, DailyPulseIn, EventCreate, PrivacyClass
from ahsan_os.services.behavioral import record_daily_pulse
from ahsan_os.services.dashboard import clock_metadata, gamification, metric_records, pulse_history, today_data, trends
from ahsan_os.services.event_store import create_event


def event(session, settings, sid='fixture', **extra):
    row, _ = create_event(session, EventCreate(source='test', source_event_id=sid,
        event_type='work.activity', occurred_at_utc=datetime.now(timezone.utc),
        source_timezone='Asia/Karachi', operational_timezone='Asia/Karachi',
        privacy_class=PrivacyClass.NON_SENSITIVE, payload={}, **extra), settings)
    return row


def test_unknown_pulse_history_and_real_xp(session, settings):
    empty = pulse_history(session, settings, 7)
    assert empty['observed_days'] == 0
    assert all(p['mood'] is None and p['state'] == 'unknown' for p in empty['points'])
    assert gamification(session, settings)['lifetime_total'] == 0
    row = event(session, settings)
    session.add(XPLedger(event_id=row.event_id, scoring_version='v2-60-25-10-5', category='completion',
        points=Decimal('10'), reason='verified completion', operational_date=row.operational_date, evidence={}))
    session.flush()
    data = gamification(session, settings)
    assert data['daily_total'] == 10
    assert data['lifetime_total'] == 10
    assert data['entries'][0]['event_id'] == row.event_id


def test_pulse_partial_fields_preserve_earlier_ratings_and_retrospective(session, settings):
    now = datetime.now(timezone.utc)
    record_daily_pulse(session, DailyPulseIn(source_event_id='one', occurred_at=now-timedelta(minutes=1), source_timezone='Asia/Karachi', mood=0, energy=None, stress=3), settings)
    record_daily_pulse(session, DailyPulseIn(source_event_id='two', occurred_at=now, source_timezone='Asia/Karachi', mood=None, energy=2, stress=None, timing='retrospective'), settings)
    data = pulse_history(session, settings, 7)
    assert data['observed_days'] == 1
    assert data['points'][-1]['submission_count'] == 2
    assert data['points'][-1]['mood'] == 0
    assert data['points'][-1]['stress'] == 3
    assert data['points'][-1]['energy'] == 2
    assert data['points'][-1]['timing'] == 'retrospective'
    assert data['averages']['mood'] == 0


def test_commands_replay_and_conflict(session, settings):
    req = CommandRequest(command='pause check-ins', source_event_id='stable-id')
    first = commands(req, 'Bearer core-secret', session, settings)
    second = commands(req, 'Bearer core-secret', session, settings)
    assert first == second
    with pytest.raises(HTTPException) as conflict:
        commands(CommandRequest(command='/retry projections', source_event_id='stable-id'), 'Bearer core-secret', session, settings)
    assert conflict.value.status_code == 409


def test_metric_sources_corrections_and_scope(session, settings):
    now = datetime.now(timezone.utc)
    rows=[]
    for index, (source, value) in enumerate([('pulshealth',7),('telegram',5)]):
        e=event(session,settings,str(index));rows.append(e)
        session.add(Metric(event_id=e.event_id,metric_name='sleep_hours',value_number=value,
            unit='h',source=source,time_start_utc=now,time_end_utc=now,
            operational_date=e.operational_date,confidence=1,payload_hash=str(index)))
    correction,_=create_event(session,EventCreate(source='google_sheets_correction',source_event_id='fix',event_type='health.corrected',
        occurred_at_utc=now,source_timezone='Asia/Karachi',operational_timezone='Asia/Karachi',privacy_class=PrivacyClass.NON_SENSITIVE,
        payload={'sleep_hours':8},supersedes_event_id=rows[0].event_id),settings)
    other=event(session,settings,'other');other.user_id='other-user'
    session.add(Metric(event_id=other.event_id,metric_name='steps',value_number=999,source='pulshealth',unit='steps',time_start_utc=now,time_end_utc=now,operational_date=other.operational_date,confidence=1,payload_hash='other'))
    session.flush()
    records=metric_records(session,settings,rows[0].operational_date,rows[0].operational_date)
    assert {r['source'] for r in records} == {'telegram','pulshealth','google_sheets_correction'}
    assert any(r['value']==8 and r['event_id']==correction.event_id for r in records)
    assert any(r['value']==7 and r['is_current'] is False for r in records)
    assert all(r['name']!='steps' for r in records)
    assert trends(session,settings)['window_days']==30


def test_timezone_boundary_and_empty_today(session, settings):
    clock=clock_metadata(session,settings,datetime(2026,10,8,0,59,tzinfo=timezone.utc))
    assert clock['operational_date']=='2026-10-07'
    assert clock['next_boundary_utc'].startswith('2026-10-08T01:00')
    assert today_data(session,settings)['metrics']==[]


def test_commands_require_auth(session, settings):
    with pytest.raises(HTTPException) as error:
        commands(CommandRequest(command='/retry projections',source_event_id='x'),None,session,settings)
    assert error.value.status_code==401


def test_pulse_idempotency_and_conflicting_reuse(session, settings):
    payload = DailyPulseIn(source_event_id='pulse-stable', occurred_at=datetime.now(timezone.utc),
                          source_timezone='Asia/Karachi', mood=0, energy=None, stress=5)
    first = daily_pulse(payload, 'Bearer core-secret', session, settings)
    retry = daily_pulse(payload, 'Bearer core-secret', session, settings)
    assert first['pulse_id'] == retry['pulse_id'] and retry['created'] is False
    with pytest.raises(HTTPException) as error:
        daily_pulse(payload.model_copy(update={'mood': 9}), 'Bearer core-secret', session, settings)
    assert error.value.status_code == 409
    assert gamification(session, settings)['lifetime_total'] == 0


def test_history_sensitive_boundary(session, settings):
    row = event(session, settings, 'sensitive-history')
    row.privacy_class = 'sensitive'
    row.payload = {'text': 'private narrative must never be returned', 'name': 'Person Name'}
    session.flush()
    data = _dashboard_view(session, settings, 'history')
    assert 'private narrative' not in str(data) and 'Person Name' not in str(data)


def test_legacy_percentage_flag_is_not_a_full_calibration(session, settings):
    from types import SimpleNamespace
    from ahsan_os.services.dashboard import calibration_is_valid
    run = SimpleNamespace(eligible_days=56, training_days=42, holdout_days=14, coverage=.9,
        validation={'percentages_unlocked': True, 'predictive_lift': .3, 'sign_stability': {'sleep': .9}})
    assert calibration_is_valid(run) is False
    run.validation['complete_calibration_gates'] = True
    assert calibration_is_valid(run) is True
    run.training_days = 20
    assert calibration_is_valid(run) is False
