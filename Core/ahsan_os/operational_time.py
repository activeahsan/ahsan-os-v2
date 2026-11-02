from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


UTC = timezone.utc


def policy_date_for(occurred_at, operational_timezone, settings):
    from .time_policy import policy_date_for as resolve
    return resolve(occurred_at,operational_timezone,settings)


def ensure_aware(value: datetime, default_timezone: str = "UTC") -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=ZoneInfo(default_timezone))
    return value


def validate_timezone(name: str) -> str:
    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown IANA timezone: {name}") from exc
    return name


def operational_date_for(
    occurred_at: datetime,
    operational_timezone: str,
    cutoff_hour: int = 6,
) -> date:
    validate_timezone(operational_timezone)
    local = ensure_aware(occurred_at).astimezone(ZoneInfo(operational_timezone))
    if local.hour < cutoff_hour:
        return (local - timedelta(days=1)).date()
    return local.date()


def active_timezone(
    base_timezone: str,
    travel_timezone: str | None,
    travel_until: date | None,
    now_utc: datetime | None = None,
) -> str:
    now_utc = ensure_aware(now_utc or datetime.now(UTC))
    if travel_timezone and travel_until:
        local_date = now_utc.astimezone(ZoneInfo(travel_timezone)).date()
        if local_date <= travel_until:
            return validate_timezone(travel_timezone)
    return validate_timezone(base_timezone)


def local_schedule_to_utc(
    local_date: date,
    hhmm: str,
    timezone_name: str,
) -> datetime:
    hour, minute = (int(part) for part in hhmm.split(":", 1))
    local = datetime.combine(local_date, time(hour, minute), ZoneInfo(validate_timezone(timezone_name)))
    return local.astimezone(UTC)
