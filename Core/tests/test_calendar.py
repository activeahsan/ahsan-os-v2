from datetime import datetime, timezone

from ahsan_os.connectors.google import reconcile_calendar
from ahsan_os.models import CalendarLink, Commitment, Event, IntegrationCredential, SyncCursor


class Request:
    def __init__(self, response):
        self.response = response

    def execute(self):
        return self.response


class Events:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def list(self, **kwargs):
        self.calls.append(kwargs)
        return Request(self.responses.pop(0))


class CalendarService:
    def __init__(self, responses):
        self.resource = Events(responses)

    def events(self):
        return self.resource


def google_event(etag: str, start_hour: int):
    return {
        "id": "manual-event-1",
        "etag": etag,
        "status": "confirmed",
        "summary": "CA study block",
        "start": {"dateTime": f"2026-09-29T{start_hour:02d}:00:00+00:00"},
        "end": {"dateTime": f"2026-09-29T{start_hour + 1:02d}:00:00+00:00"},
    }


def test_calendar_import_and_external_edit_are_idempotent(session, settings, monkeypatch):
    session.add(IntegrationCredential(integration="google", ciphertext=b"test"))
    session.commit()
    service = CalendarService([
        {"items": [google_event("e1", 12)], "nextSyncToken": "token-1"},
        {"items": [google_event("e2", 14)], "nextSyncToken": "token-2"},
        {"items": [google_event("e2", 14)], "nextSyncToken": "token-3"},
    ])
    monkeypatch.setattr("ahsan_os.connectors.google.ensure_ahsan_calendar", lambda *args: "calendar-1")
    monkeypatch.setattr("ahsan_os.connectors.google.google_credentials", lambda *args: object())
    monkeypatch.setattr("ahsan_os.connectors.google.build", lambda *args, **kwargs: service)

    assert reconcile_calendar(session, settings) == 1
    session.commit()
    commitment = session.query(Commitment).one()
    assert commitment.scheduled_start_utc.replace(tzinfo=timezone.utc) == datetime(2026, 9, 29, 12, tzinfo=timezone.utc)
    assert session.query(CalendarLink).count() == 1
    assert session.query(SyncCursor).one().cursor_value == "token-1"

    assert reconcile_calendar(session, settings) == 1
    session.commit()
    assert session.query(Commitment).one().revision == 2
    assert session.query(Commitment).one().scheduled_start_utc.replace(tzinfo=timezone.utc) == datetime(2026, 9, 29, 14, tzinfo=timezone.utc)

    assert reconcile_calendar(session, settings) == 0
    session.commit()
    assert session.query(Event).count() == 2
    assert session.query(Commitment).count() == 1
    assert service.resource.calls[1]["syncToken"] == "token-1"

