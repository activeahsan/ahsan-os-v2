from datetime import date, datetime, timezone
import json

from sqlalchemy import select, inspect, create_engine
from alembic import command
from alembic.config import Config

from ahsan_os.models import Commitment, Regime, CalendarLink, ReportPeriod, ReportRevision, ProjectionOutbox
from ahsan_os.services.reporting import process_report_schedule, ensure_weekly_period, build_report_content
from ahsan_os.settings import get_settings
from test_dashboard_repairs import measurement, AT

SATURDAY = datetime(2026, 10, 3, 2, tzinfo=timezone.utc)
SUNDAY = datetime(2026, 10, 4, 12, 30, tzinfo=timezone.utc)


def test_all_safe_inputs_freeze_before_publication(session, settings):
    event, metric = measurement(session, settings, 'calls', 20, pillar='business')
    commitment = Commitment(event_id=event.event_id, title='Never copy this narrative into report inputs',
        pillar='business', status='confirmed', scheduled_start_utc=AT,
        scheduled_end_utc=AT.replace(hour=13), created_at=AT, updated_at=AT)
    regime = Regime(user_id=settings.user_id, regime_type='travel', start_date=date(2026, 10, 1),
        end_date=date(2026, 10, 2), status='confirmed', explanation='Private narrative excluded',
        created_at=AT, updated_at=AT)
    session.add_all([commitment, regime]); session.flush()
    link = CalendarLink(commitment_id=commitment.commitment_id, calendar_id='test',
        google_event_id='synthetic', last_synced_at=AT)
    session.add(link); session.flush()
    process_report_schedule(session, settings, SATURDAY)
    report = session.scalar(select(ReportPeriod).where(ReportPeriod.period_type == 'weekly'))
    frozen = json.loads(json.dumps(report.input_snapshot))
    assert report.state == 'quantitative_ready' and report.published_at is None
    assert frozen['commitments'][0]['status'] == 'confirmed'
    assert frozen['regimes'][0]['status'] == 'confirmed'
    assert len(frozen['calendar']) == 1
    assert 'narrative' not in json.dumps(frozen)
    metric.value_number = 99
    commitment.status = 'completed'; commitment.updated_at = SUNDAY
    regime.status = 'rejected'; regime.updated_at = SUNDAY
    link.last_synced_at = SUNDAY
    session.flush()
    process_report_schedule(session, settings, SUNDAY)
    revision = session.scalar(select(ReportRevision).where(ReportRevision.report_id == report.report_id))
    assert revision.content == frozen
    assert report.input_snapshot == frozen and report.snapshot_hash


def test_delayed_publication_catches_up_before_local_1700(session, settings):
    process_report_schedule(session, settings, SATURDAY)
    process_report_schedule(session, settings, datetime(2026, 10, 5, 3, tzinfo=timezone.utc))
    weekly = session.scalar(select(ReportPeriod).where(ReportPeriod.period_type == 'weekly'))
    assert weekly.state == 'published_quantitative'
    count = session.query(ReportRevision).count()
    jobs = session.query(ProjectionOutbox).count()
    process_report_schedule(session, settings, datetime(2026, 10, 5, 4, tzinfo=timezone.utc))
    assert session.query(ReportRevision).count() == count
    assert session.query(ProjectionOutbox).count() == jobs


def test_old_pending_week_does_not_get_abandoned_after_next_cutoff(session, settings):
    previous = ensure_weekly_period(session, settings, SATURDAY)
    process_report_schedule(session, settings, datetime(2026, 10, 11, 12, 30, tzinfo=timezone.utc))
    assert previous.state == 'closed'
    assert session.scalar(select(ReportRevision).where(ReportRevision.report_id == previous.report_id))
    assert session.query(ReportPeriod).filter_by(period_type='weekly').count() == 2


def test_later_mutable_records_are_not_fabricated_as_historical_context(session, settings):
    event, _ = measurement(session, settings, 'calls', 20, pillar='business')
    session.add(Commitment(event_id=event.event_id, title='safe', pillar='business', status='completed',
                           created_at=AT, updated_at=SUNDAY))
    session.flush()
    report = ensure_weekly_period(session, settings, SUNDAY)
    content = build_report_content(session, report)
    assert content['commitments'] == []
    assert content['snapshot_warnings'][0]['category'] == 'commitment_history_unavailable'


def test_additive_snapshot_migration_preserves_existing_report(tmp_path, monkeypatch):
    url = f"sqlite+pysqlite:///{(tmp_path / 'migration.sqlite3').as_posix()}"
    monkeypatch.setenv('DATABASE_URL', url); monkeypatch.setenv('ENVIRONMENT', 'test')
    get_settings.cache_clear()
    try:
        config = Config('alembic.ini')
        command.upgrade(config, '0005_private_memory')
        engine = create_engine(url)
        with engine.begin() as connection:
            connection.exec_driver_sql("INSERT INTO report_periods (report_id,user_id,period_type,period_start,period_end,operational_timezone,cutoff_hour,state,local_context_status,created_at,updated_at) VALUES ('old','owner','weekly','2026-09-26','2026-10-02','Asia/Karachi',6,'closed','missing','2026-10-04','2026-10-04')")
        command.upgrade(config, 'head')
        assert {'input_snapshot','snapshot_hash','snapshot_locked_at'} <= {c['name'] for c in inspect(engine).get_columns('report_periods')}
        with engine.connect() as connection:
            assert connection.exec_driver_sql("SELECT state, input_snapshot FROM report_periods WHERE report_id='old'").one() == ('closed', None)
    finally:
        get_settings.cache_clear()
