from datetime import datetime, timezone

from ahsan_os.models import Event
from ahsan_os.schemas import EventCreate, PrivacyClass, SheetCorrectionIn
from ahsan_os.services.corrections import apply_sheet_correction
from ahsan_os.services.event_store import create_event


def _event(session, settings):
    return create_event(
        session,
        EventCreate(
            source="telegram",
            source_event_id="update:1",
            event_type="work.activity",
            occurred_at_utc=datetime(2026, 9, 29, 12, tzinfo=timezone.utc),
            source_timezone="Asia/Karachi",
            operational_timezone="Asia/Karachi",
            privacy_class=PrivacyClass.NON_SENSITIVE,
            payload={"calls": 10, "revision": 1, "safe_summary": "Ten calls."},
        ),
        settings,
    )


def test_source_event_is_idempotent(session, settings):
    first, created_first = _event(session, settings)
    second, created_second = _event(session, settings)
    assert created_first is True
    assert created_second is False
    assert first.event_id == second.event_id


def test_correction_supersedes_without_overwriting(session, settings):
    original, _ = _event(session, settings)
    row, corrected, created = apply_sheet_correction(
        session,
        SheetCorrectionIn(
            correction_id="correction-1",
            target_record_id=original.event_id,
            field="calls",
            new_value=12,
            reason="I missed two attempts",
            effective_at=datetime(2026, 9, 29, 13, tzinfo=timezone.utc),
            revision=1,
        ),
        settings,
    )
    assert created is True
    assert row.status == "processed"
    assert corrected.supersedes_event_id == original.event_id
    assert original.payload["calls"] == 10
    assert corrected.payload["calls"] == 12
    assert session.query(Event).count() == 2
