"""One field-wise pulse projection for all consumers, including frozen snapshots."""
from types import SimpleNamespace
from sqlalchemy import select
from ..models import DailyPulse
from ..operational_time import ensure_aware

FIELDS = ('mood', 'energy', 'stress')


def fold_pulses(rows):
    if not rows:
        return None
    rows = sorted(rows, key=lambda r: (ensure_aware(r.created_at), r.pulse_id))
    latest = rows[-1]
    state = {key: None for key in FIELDS}
    observed_at = {}
    sources = {}
    for row in rows:
        mask = (row.submission_meta or {}).get('fields')
        if mask is None:
            mask = [key for key in FIELDS if getattr(row, key) is not None]
        for key in mask:
            state[key] = getattr(row, key)
            observed_at[key] = ensure_aware(row.occurred_at_utc)
            sources[key] = row.pulse_id
    return SimpleNamespace(**state, pulse_id=latest.pulse_id, operational_date=latest.operational_date,
        occurred_at_utc=latest.occurred_at_utc, timing=latest.timing, context_tag=latest.context_tag,
        revision=len(rows), field_observed_at=observed_at, field_sources=sources)


def effective_pulse(session, user_id, day, *, watermark=None, before=None):
    query = select(DailyPulse).where(DailyPulse.user_id == user_id, DailyPulse.operational_date == day)
    if watermark is not None:
        query = query.where(DailyPulse.created_at <= watermark)
    if before is not None:
        query = query.where(DailyPulse.occurred_at_utc <= before)
    return fold_pulses(list(session.scalars(query)))
