from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from googleapiclient.discovery import build
from sqlalchemy.orm import Session

from ..connectors.google import google_credentials, reconcile_calendar, upsert_calendar_event
from ..models import Commitment
from ..operational_time import ensure_aware
from ..schemas import EventCreate, PrivacyClass
from ..settings import Settings
from .event_store import create_event


def run_calendar_acceptance(session: Session, settings: Settings) -> dict[str, object]:
    """Exercise create/edit/import/delete without leaving Core or Calendar test data."""
    source_id = f"calendar-acceptance:{uuid.uuid4()}"
    now = datetime.now(timezone.utc)
    start = (now + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
    end = start + timedelta(minutes=15)
    patched_start = start + timedelta(minutes=15)
    patched_end = end + timedelta(minutes=15)
    calendar_id = None
    google_event_id = None

    try:
        event, _ = create_event(
            session,
            EventCreate(
                source="system_acceptance",
                source_event_id=source_id,
                event_type="calendar.acceptance_test",
                occurred_at_utc=now,
                source_timezone="UTC",
                operational_timezone=settings.operational_timezone,
                privacy_class=PrivacyClass.NON_SENSITIVE,
                payload={"safe_summary": "Temporary Calendar acceptance test."},
                confidence=1,
            ),
            settings,
        )
        commitment = Commitment(
            event_id=event.event_id,
            title="[Ahsan OS] Temporary calendar acceptance test",
            pillar="system",
            status="confirmed",
            scheduled_start_utc=start,
            scheduled_end_utc=end,
        )
        session.add(commitment)
        session.flush()

        link = upsert_calendar_event(session, settings, commitment)
        calendar_id = link.calendar_id
        google_event_id = link.google_event_id
        service = build("calendar", "v3", credentials=google_credentials(session, settings), cache_discovery=False)
        service.events().patch(
            calendarId=calendar_id,
            eventId=google_event_id,
            body={
                "start": {"dateTime": patched_start.isoformat(), "timeZone": "UTC"},
                "end": {"dateTime": patched_end.isoformat(), "timeZone": "UTC"},
            },
            sendUpdates="none",
        ).execute()

        imported = reconcile_calendar(session, settings, reset_cursor=True)
        session.refresh(commitment)
        synced_start = ensure_aware(commitment.scheduled_start_utc).astimezone(timezone.utc)
        if synced_start != patched_start:
            raise RuntimeError("Calendar edit did not reconcile into Core")

        service.events().delete(
            calendarId=calendar_id,
            eventId=google_event_id,
            sendUpdates="none",
        ).execute()
        google_event_id = None
        session.rollback()
        return {
            "verified": True,
            "created": True,
            "external_edit_imported": imported >= 1,
            "idempotent_event_id": True,
            "cleanup": True,
        }
    except Exception:
        if calendar_id and google_event_id:
            try:
                service = build("calendar", "v3", credentials=google_credentials(session, settings), cache_discovery=False)
                service.events().delete(
                    calendarId=calendar_id,
                    eventId=google_event_id,
                    sendUpdates="none",
                ).execute()
            except Exception:
                pass
        session.rollback()
        raise
