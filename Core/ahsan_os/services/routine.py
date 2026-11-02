"""Versioned owner routine; defaults stay conservative until explicitly saved."""
from datetime import datetime
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from ..models import Profile, utc_now


class RoutinePreferences(BaseModel):
    model_config = ConfigDict(extra='forbid')
    version: Literal[1] = 1
    active_pillars: list[str] = Field(default_factory=lambda: ['business', 'health', 'learning', 'ca_studies'])
    morning: str = Field(default='06:00', pattern=r'^(?:[01]\d|2[0-3]):[0-5]\d$')
    evening: str = Field(default='20:30', pattern=r'^(?:[01]\d|2[0-3]):[0-5]\d$')
    quiet_start: str = Field(default='21:15', pattern=r'^(?:[01]\d|2[0-3]):[0-5]\d$')
    quiet_end: str = Field(default='05:30', pattern=r'^(?:[01]\d|2[0-3]):[0-5]\d$')
    sleep_start: str = Field(default='21:30', pattern=r'^(?:[01]\d|2[0-3]):[0-5]\d$')
    sleep_end: str = Field(default='05:00', pattern=r'^(?:[01]\d|2[0-3]):[0-5]\d$')
    private_telegram_recall: bool = False


def explicit_rest_day(text):
    """Only short, unambiguous present-day statements; not questions or plans."""
    text=text.strip().lower().replace('’',"'").rstrip('.!')
    if len(text)>100:return None
    if re.fullmatch(r"(?:rest day(?: today)?|today (?:is|was) a rest day|(?:it's|it is|it was) a rest day(?: today)?|i(?:'m| am) taking a rest day(?: today)?|i took a rest day today|i rested today)",text):
        return True
    if text in {'not a rest day','today is not a rest day','cancel rest day'}:
        return False
    return None


def routine_preferences(session, settings):
    profile = session.get(Profile, settings.user_id)
    raw = (profile.profile_data or {}).get('routine', {}) if profile else {}
    return RoutinePreferences.model_validate(raw).model_dump()


def is_quiet(local_now: datetime, preferences: dict) -> bool:
    clock = local_now.strftime('%H:%M')
    start, end = preferences['quiet_start'], preferences['quiet_end']
    return start <= clock < end if start < end else clock >= start or clock < end


def save_routine(session, settings, preferences: dict, expected_revision: int):
    from .owner_lock import lock_owner
    profile = lock_owner(session, settings.user_id)
    if profile.revision != expected_revision:
        raise ValueError('Routine changed; reload before saving')
    clean = RoutinePreferences.model_validate(preferences).model_dump()
    if len(set(clean['active_pillars'])) != len(clean['active_pillars']) or not set(clean['active_pillars']) <= {'business', 'work', 'health', 'learning', 'ca_studies'}:
        raise ValueError('Unknown pillar')
    profile.profile_data = {**profile.profile_data, 'routine': clean}
    profile.revision += 1
    profile.updated_at = utc_now()
    return {'preferences': clean, 'revision': profile.revision}
