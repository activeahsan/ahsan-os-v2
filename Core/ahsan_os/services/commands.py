from __future__ import annotations

import re
import hashlib
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from ..models import Profile, utc_now
from ..operational_time import validate_timezone
from ..schemas import EventCreate, PrivacyClass
from .event_store import create_event, queue_projection
from ..settings import Settings
from .retention import apply_vacation_retention


TZ_ALIASES = {
    "karachi": "Asia/Karachi",
    "pakistan": "Asia/Karachi",
    "london": "Europe/London",
    "dubai": "Asia/Dubai",
    "new york": "America/New_York",
    "toronto": "America/Toronto",
}


def _parse_date(text: str, now: datetime) -> date:
    cleaned = text.strip().replace(",", "")
    for pattern in ("%Y-%m-%d", "%B %d %Y", "%b %d %Y", "%B %d", "%b %d"):
        try:
            parsed = datetime.strptime(cleaned, pattern).date()
            if "%Y" not in pattern:
                parsed = parsed.replace(year=now.year)
                if parsed < now.date() - timedelta(days=2):
                    parsed = parsed.replace(year=now.year + 1)
            return parsed
        except ValueError:
            continue
    raise ValueError("Use a date such as 2026-10-20 or October 20")


def _profile(session: Session, settings: Settings) -> Profile:
    profile = session.get(Profile, settings.user_id)
    if profile is None:
        profile = Profile(user_id=settings.user_id, operational_timezone=settings.operational_timezone)
        session.add(profile)
        session.flush()
    return profile


def execute_system_command(session: Session, command: str, settings: Settings, *, source_event_id: str | None = None) -> dict | None:
    text = command.strip()
    profile = _profile(session, settings)
    now = datetime.now(timezone.utc)

    log = re.fullmatch(r"/?log\s+(business|work|health|learning|ca|study)\s+(planned|started|completed)\s+(.+)", text, re.IGNORECASE)
    if log:
        from .actions import execute_typed_action
        pillar, status, summary = log.group(1).lower(), log.group(2).lower(), log.group(3).strip()
        if len(summary) > 1000:
            raise ValueError("Log summary is too long")
        evidence_match = re.search(r"\bevidence:\s*(.+)$", summary, re.IGNORECASE)
        evidence = evidence_match.group(1).strip()[:500] if evidence_match else None
        if status == 'completed' and not evidence:
            raise ValueError('Completed work requires evidence')
        return execute_typed_action(session, settings, 'log', {'pillar': 'ca_studies' if pillar in {'ca','study'} else pillar,
            'status':status, 'summary':summary, 'evidence':evidence}, source_event_id or f'command:{hashlib.sha256(text.encode()).hexdigest()[:24]}', True)

    if re.fullmatch(r"resume\s+check-?ins", text, re.IGNORECASE):
        profile.checkins_paused_until = None
        profile.revision += 1
        profile.updated_at = utc_now()
        return {"type": "checkins_resumed", "message": "Check-ins resumed."}
    snooze = re.fullmatch(r"snooze\s+check-?ins\s+(\d{1,3})\s+minutes", text, re.IGNORECASE)
    if snooze:
        minutes = int(snooze.group(1))
        if not 1 <= minutes <= 720:
            raise ValueError("Snooze must be between one and 720 minutes")
        profile.checkins_paused_until = now + timedelta(minutes=minutes)
        profile.revision += 1
        profile.updated_at = utc_now()
        return {"type": "checkins_snoozed", "message": f"Check-ins snoozed for {minutes} minutes."}

    if re.fullmatch(r"/?retry\s+projections", text, re.IGNORECASE):
        from ..connectors.google import requeue_google_projections

        requeued = requeue_google_projections(session, settings.user_id)
        return {
            "type": "projections_requeued",
            "requeued": requeued,
            "message": f"Requeued {requeued} Google projection job(s).",
        }

    if re.fullmatch(r"/?rematerialize\s+obsidian\s+health", text, re.IGNORECASE):
        from .sync import requeue_obsidian_health_projections

        requeued = requeue_obsidian_health_projections(session)
        return {
            "type": "obsidian_health_rematerialized",
            "requeued": requeued,
            "message": f"Requeued {requeued} Obsidian health projection job(s).",
        }

    vacation = re.fullmatch(r"/?vacation\s+until\s+(.+)", text, re.IGNORECASE)
    if vacation:
        until = _parse_date(vacation.group(1), now.astimezone(ZoneInfo(profile.operational_timezone)))
        profile.vacation_until = until
        profile.revision += 1
        profile.updated_at = utc_now()
        extended = apply_vacation_retention(
            session,
            profile,
            default_days=settings.envelope_retention_days,
            maximum_days=settings.envelope_vacation_max_days,
        )
        return {
            "type": "vacation_mode",
            "vacation_until": until.isoformat(),
            "envelopes_extended": extended,
            "message": f"Vacation retention is active through {until.isoformat()}. Check-ins are unchanged.",
        }

    travel = re.fullmatch(r"travel\s+mode\s+(.+?)\s+until\s+(.+)", text, re.IGNORECASE)
    if travel:
        requested = travel.group(1).strip()
        tz_name = TZ_ALIASES.get(requested.lower(), requested)
        validate_timezone(tz_name)
        until = _parse_date(travel.group(2), now.astimezone(ZoneInfo(tz_name)))
        profile.travel_timezone = tz_name
        profile.travel_until = until
        profile.revision += 1
        profile.updated_at = utc_now()
        return {
            "type": "travel_mode",
            "timezone": tz_name,
            "travel_until": until.isoformat(),
            "message": f"Travel mode set to {tz_name} through {until.isoformat()}. Historical dates will not change.",
        }

    pause = re.fullmatch(r"pause\s+check-?ins(?:\s+until\s+(.+))?", text, re.IGNORECASE)
    if pause:
        if pause.group(1):
            until_date = _parse_date(pause.group(1), now)
            paused_until = datetime.combine(until_date + timedelta(days=1), datetime.min.time(), timezone.utc)
        else:
            paused_until = now + timedelta(days=1)
        profile.checkins_paused_until = paused_until
        profile.revision += 1
        profile.updated_at = utc_now()
        return {
            "type": "checkins_paused",
            "paused_until": paused_until.isoformat(),
            "message": f"Check-ins paused until {paused_until.isoformat()}.",
        }
    return None
