from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ahsan_os.database import Base, build_engine
from ahsan_os.models import Conversation, Event, JobRun
from ahsan_os.services.ai import _context_pack, degraded_interpretation
from ahsan_os.services.costs import analysis_allowed, reserve_openai_usage, record_openai_usage, current_month_estimated_usd
from ahsan_os.services.metric_resolution import normalize_measurement
from ahsan_os.services.routine import is_quiet, RoutinePreferences


def test_essential_never_bypasses_hard_ceiling(session, settings):
    session.add(JobRun(job_name='openai_usage', status='completed', detail={'estimated_usd': '6'}))
    session.flush()
    assert not analysis_allowed(session, settings, essential=True)
    assert not analysis_allowed(session, settings, essential=False)


def test_durable_budget_survives_caller_rollback(tmp_path, settings):
    engine = build_engine('sqlite:///' + str(tmp_path / 'budget.sqlite'))
    Base.metadata.create_all(engine)
    settings.openai_monthly_hard_ceiling_usd = 0.1
    with Session(engine) as session:
        receipt = reserve_openai_usage(session, settings, input_bound=100000,
                                      output_bound=100000, operation='test')
        assert receipt
        session.rollback()
        assert reserve_openai_usage(session, settings, input_bound=100000,
                                    output_bound=100000, operation='test') is None
        record_openai_usage(session, settings, input_tokens=10, output_tokens=10,
                            operation='test', reservation_id=receipt)
        session.rollback()
    with Session(engine) as session:
        assert current_month_estimated_usd(session) == Decimal('0.000006')
        assert session.get(JobRun, receipt).status == 'completed'


def test_context_excludes_other_owner_and_orphans(session):
    session.add_all([
        Conversation(user_id='owner', source='telegram', source_event_id='a', role='user',
                     content='owner-visible', privacy_class='non_sensitive'),
        Conversation(user_id='other', source='telegram', source_event_id='b', role='user',
                     content='never-visible', privacy_class='non_sensitive'),
        Conversation(source='telegram', source_event_id='c', role='user',
                     content='orphan-invisible', privacy_class='non_sensitive'),
    ])
    session.flush()
    context = _context_pack(session, 'owner')
    assert 'owner-visible' in context
    assert 'never-visible' not in context and 'orphan-invisible' not in context


def test_fallback_prose_is_not_assumed_public():
    result = degraded_interpretation('Something unexpected happened with my family today')
    assert result.privacy_class == 'sensitive'
    assert 'family' not in result.safe_summary


def test_historical_metric_alias_preserves_original():
    row = normalize_measurement({'name': 'CA lecture parts completed', 'value': 1,
                                 'unit': 'part', 'pillar': 'completion'})
    assert row['name'] == 'lecture_parts' and row['unit'] == 'parts'
    assert row['pillar'] == 'ca_studies'
    assert row['original_name'] == 'CA lecture parts completed'
    row = normalize_measurement({'name': 'self-reported sleep duration', 'value': 7,
                                 'unit': 'hours (approx.)', 'pillar': 'health'})
    assert row['name'] == 'sleep_duration' and row['approximate']


def test_overnight_quiet_window():
    preferences = RoutinePreferences().model_dump()
    for hour, minute in [(21, 15), (23, 50), (0, 0), (5, 29)]:
        assert is_quiet(datetime(2026, 10, 13, hour, minute), preferences)
    for hour, minute in [(5, 30), (6, 0), (20, 30)]:
        assert not is_quiet(datetime(2026, 10, 13, hour, minute), preferences)
