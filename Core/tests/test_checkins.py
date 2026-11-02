from datetime import datetime, timezone

from ahsan_os.models import Conversation, ProjectionOutbox
from ahsan_os.services.checkins import schedule_due_checkins
from ahsan_os.services.telegram_delivery import reply_text


def test_morning_prompt_does_not_repeat_pulshealth_instructions(session, settings):
    queued = schedule_due_checkins(
        session,
        settings,
        now_utc=datetime(2026, 10, 1, 1, 5, tzinfo=timezone.utc),
    )

    assert queued == 1
    job = session.query(ProjectionOutbox).one()
    prompt=reply_text(job,settings)
    assert 'Morning check-in' in prompt
    assert "PulsHealth" not in prompt
    assert "AhsanSync" not in prompt
    assert "shortcuts://" not in prompt


def test_checkin_does_not_wake_user_who_just_said_they_are_sleeping(session, settings):
    now = datetime(2026, 10, 1, 1, 5, tzinfo=timezone.utc)
    session.add(Conversation(
        user_id=settings.user_id,source="telegram", source_event_id="sleeping-1", role="user",
        content="I did not sleep and now I'm sleeping.", privacy_class="non_sensitive",
        created_at=datetime(2026, 10, 1, 0, 50, tzinfo=timezone.utc),
    ))
    session.flush()

    assert schedule_due_checkins(session, settings, now_utc=now) == 0
    assert session.query(ProjectionOutbox).count() == 0


def test_no_sleep_report_is_not_followed_by_sleep_data_request(session, settings):
    now = datetime(2026, 10, 1, 1, 5, tzinfo=timezone.utc)
    session.add(Conversation(
        user_id=settings.user_id,source="telegram", source_event_id="no-sleep-1", role="user",
        content="I did not sleep last night.", privacy_class="non_sensitive",
        created_at=datetime(2026, 10, 1, 0, 50, tzinfo=timezone.utc),
    ))
    session.flush()

    assert schedule_due_checkins(session, settings, now_utc=now) == 1
    prompt = reply_text(session.query(ProjectionOutbox).one(),settings)
    assert "hadn't slept" in prompt
    assert "PulsHealth" not in prompt
