from datetime import date, datetime, timezone

from ahsan_os.models import Event, Metric, Profile, XPLedger
from ahsan_os.schemas import EventCreate, HealthIngest, HealthMetric, PrivacyClass
from ahsan_os.services.event_store import create_event
from ahsan_os.services.health import ingest_health
from ahsan_os.services.insights import evidence_label
from ahsan_os.services.scoring import award_for_event


def test_health_replay_deduplicates(session, settings):
    payload = HealthIngest(
        submission_id="shortcut-2026-09-29",
        timezone="Asia/Karachi",
        attempted_at=datetime(2026, 9, 29, 8, tzinfo=timezone.utc),
        metrics=[
            HealthMetric(
                name="steps",
                value=5000,
                unit="count",
                start_at=datetime(2026, 9, 28, 19, tzinfo=timezone.utc),
                end_at=datetime(2026, 9, 29, 8, tzinfo=timezone.utc),
            )
        ],
    )
    first_id, first_created = ingest_health(session, payload, settings)
    second_id, second_created = ingest_health(session, payload, settings)
    assert first_id == second_id
    assert first_created is True and second_created is False
    assert session.query(Metric).count() == 1


def test_phone_timezone_is_advisory_until_travel_mode_is_enabled(session, settings):
    session.add(Profile(user_id=settings.user_id, operational_timezone="Asia/Karachi"))
    payload = HealthIngest(
        submission_id="shortcut-london-1",
        timezone="Europe/London",
        attempted_at=datetime(2026, 9, 29, 8, tzinfo=timezone.utc),
        metrics=[
            HealthMetric(
                name="steps",
                value=100,
                unit="count",
                start_at=datetime(2026, 9, 29, 7, tzinfo=timezone.utc),
                end_at=datetime(2026, 9, 29, 8, tzinfo=timezone.utc),
            )
        ],
    )
    event_id, _ = ingest_health(session, payload, settings)
    event = session.get(Event, event_id)
    assert event.source_timezone == "Europe/London"
    assert event.operational_timezone == "Asia/Karachi"


def test_plans_and_starts_earn_zero_xp(session, settings):
    for index, status in enumerate(("planned", "started")):
        event, _ = create_event(
            session,
            EventCreate(
                source="test",
                source_event_id=f"plan-{index}",
                event_type="plan.study",
                occurred_at_utc=datetime(2026, 9, 29, 12, tzinfo=timezone.utc),
                source_timezone="Asia/Karachi",
                operational_timezone="Asia/Karachi",
                privacy_class=PrivacyClass.NON_SENSITIVE,
                payload={"status": status},
            ),
            settings,
        )
        assert award_for_event(session, event) is None
    assert session.query(XPLedger).count() == 0


def test_verified_completion_award_is_idempotent(session, settings):
    event, _ = create_event(
        session,
        EventCreate(
            source="test",
            source_event_id="complete-1",
            event_type="completion.study",
            occurred_at_utc=datetime(2026, 9, 29, 12, tzinfo=timezone.utc),
            source_timezone="Asia/Karachi",
            operational_timezone="Asia/Karachi",
            privacy_class=PrivacyClass.NON_SENSITIVE,
            payload={"status": "completed", "evidence": {"questions": 20}, "xp": 10},
        ),
        settings,
    )
    first = award_for_event(session, event)
    second = award_for_event(session, event)
    assert first.xp_id == second.xp_id
    assert session.query(XPLedger).count() == 1


def test_behavioral_threshold_labels():
    assert evidence_label(6) == "observation only"
    assert evidence_label(7) == "possible pattern"
    assert evidence_label(20) == "possible pattern"
    assert evidence_label(21) == "repeated association"
