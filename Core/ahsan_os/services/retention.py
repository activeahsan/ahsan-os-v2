from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..models import EncryptedEnvelope, Profile, utc_now
from ..operational_time import ensure_aware
from .event_store import queue_projection


def calculate_envelope_expiry(
    received_at: datetime,
    default_days: int,
    vacation_until: date | None,
    maximum_days: int,
) -> datetime:
    received_at = received_at.astimezone(timezone.utc)
    default_expiry = received_at + timedelta(days=default_days)
    maximum_expiry = received_at + timedelta(days=maximum_days)
    if vacation_until is None:
        return default_expiry
    requested = datetime.combine(vacation_until + timedelta(days=1), time.min, timezone.utc)
    return min(max(default_expiry, requested), maximum_expiry)


def apply_vacation_retention(
    session: Session,
    profile: Profile,
    *,
    default_days: int,
    maximum_days: int,
) -> int:
    changed = 0
    envelopes = session.scalars(
        select(EncryptedEnvelope).where(
            EncryptedEnvelope.status.in_(
                ["awaiting_windows", "awaiting_windows_reply_delivered", "processing_failed"]
            )
        )
    )
    for envelope in envelopes:
        expiry = calculate_envelope_expiry(
            envelope.received_at,
            default_days,
            profile.vacation_until,
            maximum_days,
        )
        if expiry != envelope.expires_at:
            envelope.expires_at = expiry
            changed += 1
    return changed


def process_envelope_retention(
    session: Session,
    now: datetime | None = None,
    *,
    telegram_chat_id: int | None = None,
) -> dict[str, int]:
    now = (now or utc_now()).astimezone(timezone.utc)
    warned_7d = warned_24h = expired = 0
    envelopes = list(
        session.scalars(
            select(EncryptedEnvelope).where(
                # Cloud delivery is a durable vault queue, not an expiring
                # offline-Windows mailbox. Never expire an unmaterialized save.
                EncryptedEnvelope.recipient_type == 'windows',
                EncryptedEnvelope.status.in_(
                    ["awaiting_windows", "awaiting_windows_reply_delivered", "processing_failed"]
                )
            )
        )
    )
    for envelope in envelopes:
        remaining = ensure_aware(envelope.expires_at).astimezone(timezone.utc) - now
        if remaining <= timedelta(0):
            session.delete(envelope)
            expired += 1
            continue
        if remaining <= timedelta(hours=24) and envelope.warned_24h_at is None:
            queue_projection(
                session,
                event_id=None,
                user_id=envelope.user_id,
                target="telegram",
                job_type="retention_warning",
                payload={"chat_id": telegram_chat_id, "text": "A sensitive entry will expire within 24 hours. Reconnect the Windows worker."},
                dedupe_key=f"envelope:{envelope.envelope_id}:warning:24h",
            )
            envelope.warned_24h_at = now
            warned_24h += 1
        elif remaining <= timedelta(days=7) and envelope.warned_7d_at is None:
            queue_projection(
                session,
                event_id=None,
                user_id=envelope.user_id,
                target="telegram",
                job_type="retention_warning",
                payload={"chat_id": telegram_chat_id, "text": "A sensitive entry will expire within seven days. Reconnect the Windows worker."},
                dedupe_key=f"envelope:{envelope.envelope_id}:warning:7d",
            )
            envelope.warned_7d_at = now
            warned_7d += 1
    session.flush()
    return {"warned_7d": warned_7d, "warned_24h": warned_24h, "expired": expired}
