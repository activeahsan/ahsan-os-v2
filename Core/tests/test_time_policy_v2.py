from datetime import datetime,date,timedelta,timezone
from zoneinfo import ZoneInfo
import pytest
from sqlalchemy import select
from ahsan_os.time_policy import policy_date_for,day_bounds,closed_window
from ahsan_os.models import ReportPeriod,utc_now
from ahsan_os.services.reporting import process_report_schedule,publish_report,build_report_content
from ahsan_os.services.report_periods_v2 import bounds,ensure_period,transition_periods


def configured(settings):
    settings.calendar_day_effective_at=datetime(2026,10,15,tzinfo=ZoneInfo('Asia/Karachi'))
    return settings


def test_midnight_transition_and_late_records_preserve_legacy(settings):
    configured(settings)
    before=datetime(2026,10,14,1,tzinfo=ZoneInfo('Asia/Karachi'))
    after=before+timedelta(days=1)
    assert policy_date_for(before,'Asia/Karachi',settings)==date(2026,10,13)
    assert policy_date_for(after,'Asia/Karachi',settings)==date(2026,10,15)
    assert day_bounds(date(2026,10,14),'Asia/Karachi',settings)[1]==settings.calendar_day_effective_at
    assert closed_window(date(2026,10,18),'weekly')==(date(2026,10,11),date(2026,10,18))
    assert (day_bounds(date(2026,10,18),'Asia/Karachi',settings)[1]-day_bounds(date(2026,10,18),'Asia/Karachi',settings)[0]).total_seconds()==86400


def test_report_transition_windows_are_nonoverlapping_and_freeze_at_publication(session,settings):
    configured(settings)
    at=datetime(2026,10,18,7,tzinfo=ZoneInfo('Asia/Karachi'))
    transition_periods(session,settings)
    row=ensure_period(session,settings,'weekly',at)
    assert row.policy_meta['partial'] and bounds(row)[0]==settings.calendar_day_effective_at
    assert bounds(row)[1]==datetime(2026,10,18,tzinfo=ZoneInfo('Asia/Karachi'))
    assert not row.input_snapshot
    process_report_schedule(session,settings,at)
    assert row.input_snapshot is None
    process_report_schedule(session,settings,at+timedelta(hours=2))
    assert row.input_snapshot is not None and row.published_at
    snapshot=row.snapshot_hash
    process_report_schedule(session,settings,at+timedelta(hours=3))
    assert row.snapshot_hash==snapshot
    legacy=session.scalar(select(ReportPeriod).where(ReportPeriod.period_type=='weekly_partial',ReportPeriod.cutoff_hour==6))
    assert bounds(legacy)[1]==bounds(row)[0]


def test_confirmed_time_policy_cannot_be_reset_by_configuration(session,settings):
    configured(settings)
    from ahsan_os.schemas import EventCreate
    from ahsan_os.services.event_store import create_event
    def data(key):return EventCreate(source='synthetic',source_event_id=key,event_type='activity.logged',
        occurred_at_utc=datetime(2026,10,16,tzinfo=timezone.utc),source_timezone='Asia/Karachi',
        operational_timezone='Asia/Karachi',privacy_class='non_sensitive',payload={},confidence=1)
    row,_=create_event(session,data('v2'),settings)
    assert row.time_policy_version==2
    settings.calendar_day_effective_at=None
    with pytest.raises(ValueError,match='pinned'):create_event(session,data('reset'),settings)
