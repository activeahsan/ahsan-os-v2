"""Read-only, user-scoped projections for the command center. No synthetic data."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from statistics import median
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import CalendarLink, Commitment, DailyPulse, Event, Insight, Metric, Profile, XPLedger
from ..operational_time import active_timezone, ensure_aware, operational_date_for
from ..settings import Settings
from .behavioral import context_load_for_date
from .scoring import CATEGORY_CAPS, SCORING_VERSION
from .metric_resolution import resolve_metrics
from .metric_resolution import PILLAR_ALIASES
from .routine import routine_preferences
from .metric_resolution import preferred_measurement


def communication_links(session, settings):
    from .accountability import policy
    preferences, _ = policy(session, settings)
    channel = settings.notification_channel
    url = None
    if channel == 'discord' and settings.discord_guild_id.isdigit() and settings.discord_dm_channel_id.isdigit():
        url = f'https://discord.com/channels/{settings.discord_guild_id}/{settings.discord_dm_channel_id}'
    elif channel == 'telegram' and getattr(settings, 'telegram_bot_username', None):
        url = f'https://t.me/{settings.telegram_bot_username}'
    return {'assistant_url': preferences.assistant_url, 'notification_channel': channel,
            'notification_url': url}

def pillar_data(session: Session, settings: Settings) -> dict:
    clock=clock_metadata(session,settings)
    end=date.fromisoformat(clock['operational_date']);start=end-timedelta(days=29)
    rows=metric_records(session,settings,start,end)
    events=list(session.scalars(select(Event).where(Event.user_id==settings.user_id,
        Event.privacy_class!='local_only',Event.operational_date.between(start,end))))
    counts=defaultdict(int)
    for event in events:
        pillar=event.payload.get('pillar') or event.event_type.split('.')[0]
        counts[PILLAR_ALIASES.get(pillar,pillar)]+=1
    for r in rows:
        if r['is_current'] and r['pillar'] == 'ca_studies':
            counts['ca_studies'] = len({p['event_id'] for p in rows if p['is_current'] and p['pillar'] == 'ca_studies'})
    return {**clock,'window_days':30,'event_counts':dict(counts),
        'active_pillars': routine_preferences(session, settings)['active_pillars'],
        'metrics':[r for r in rows if r['is_current']],
        'coverage_days':len({e.operational_date for e in events})}


def clock_metadata(session: Session, settings: Settings, now: datetime | None = None) -> dict:
    now = ensure_aware(now or datetime.now(timezone.utc))
    profile = session.get(Profile, settings.user_id)
    tz = active_timezone(profile.operational_timezone if profile else settings.operational_timezone,
                         profile.travel_timezone if profile else None,
                         profile.travel_until if profile else None, now)
    from ..time_policy import policy_date_for,day_bounds,version_at
    day = policy_date_for(now,tz,settings)
    boundary = day_bounds(day,tz,settings)[1]
    return {"operational_date": day.isoformat(), "timezone": tz,
            "server_now_utc": now.astimezone(timezone.utc).isoformat(),
            "next_boundary_utc": boundary.astimezone(timezone.utc).isoformat(), 'time_policy_version':version_at(now,settings)}


def metric_records(session: Session, settings: Settings, start: date, end: date) -> list[dict]:
    return resolve_metrics(session, settings.user_id, start, end)


def owned_insights(session: Session, settings: Settings) -> list[Insight]:
    # Legacy insights have no owner column. Never expose an orphan or mixed-owner hypothesis.
    owned = set(session.scalars(select(Event.event_id).where(Event.user_id == settings.user_id,
                Event.privacy_class != 'local_only')))
    rows = session.scalars(select(Insight).order_by(Insight.updated_at.desc()).limit(100))
    return [row for row in rows if (ids := set(row.supporting_event_ids + row.counterevidence_event_ids)) and ids <= owned]


def calibration_is_valid(run) -> bool:
    validation = run.validation or {}
    stability = list((validation.get('sign_stability') or {}).values())
    return (validation.get('percentages_unlocked') is True
            and validation.get('complete_calibration_gates') is True
            and run.eligible_days >= 56 and run.training_days >= 42 and run.holdout_days >= 14
            and float(run.coverage) >= .7 and validation.get('predictive_lift', 0) >= .1
            and bool(stability) and all(value >= .7 for value in stability))


def commitment_records(session: Session, settings: Settings, *, active_only: bool = False) -> list[dict]:
    query = select(Commitment).join(Event, Commitment.event_id == Event.event_id).where(Event.user_id == settings.user_id,Commitment.archived_at.is_(None))
    if active_only:
        query = query.where(Commitment.status.in_(["proposed", "confirmed", "in_progress"]))
    rows = list(session.scalars(query.order_by(Event.created_at.desc(),Commitment.commitment_id.desc()).limit(100)))
    links = {r.commitment_id: r for r in session.scalars(select(CalendarLink).where(CalendarLink.commitment_id.in_([c.commitment_id for c in rows])))} if rows else {}
    import base64
    result = []
    for row in rows:
        link = links.get(row.commitment_id)
        eid = base64.urlsafe_b64encode(f"{link.google_event_id} {link.calendar_id}".encode()).decode().rstrip("=") if link else None
        result.append({"id": row.commitment_id, "title": row.title, "pillar": row.pillar, "status": row.status,
                       "start": ensure_aware(row.scheduled_start_utc).isoformat() if row.scheduled_start_utc else None,
                       "scheduled_start": ensure_aware(row.scheduled_start_utc).isoformat() if row.scheduled_start_utc else None,
                       "end": ensure_aware(row.scheduled_end_utc).isoformat() if row.scheduled_end_utc else None,
                       "event_id": row.event_id, "evidence_event_id": row.evidence_event_id,
                       "revision":row.revision, "created_at": ensure_aware(row.created_at).isoformat(),
                       "overdue": bool((row.scheduled_end_utc or row.scheduled_start_utc) and ensure_aware(row.scheduled_end_utc or row.scheduled_start_utc)<datetime.now(timezone.utc) and row.status in ('proposed','confirmed','in_progress')),
                       "calendar_url": f"https://calendar.google.com/calendar/event?eid={eid}" if eid else None})
    return result


def gamification(session: Session, settings: Settings) -> dict:
    clock = clock_metadata(session, settings)
    rows = list(session.scalars(select(XPLedger).join(Event, XPLedger.event_id == Event.event_id)
                              .where(Event.user_id == settings.user_id).order_by(XPLedger.created_at)))
    today = [r for r in rows if r.operational_date.isoformat() == clock["operational_date"] and r.scoring_version == SCORING_VERSION]
    return {**clock, "scoring_version": SCORING_VERSION, "daily_total": sum(float(r.points) for r in today),
            'rules': {'completion': '10 XP for an explicitly completed activity, with self-reported or linked evidence.',
                'outcome': '5 XP for a distinct achieved result with supporting evidence.',
                'capacity': '2 XP for deliberately completed, measured exercise or recovery.',
                'review': '1 XP for a completed reflection or review.'},
            "daily_cap": 100, "lifetime_total": sum(float(r.points) for r in rows),
            "categories": [{"category": name, "earned": sum(float(r.points) for r in today if r.category == name),
                            "cap": float(cap)} for name, cap in CATEGORY_CAPS.items()],
            "entries": [{"xp_id": r.xp_id, "event_id": r.event_id, "category": r.category,
                         "points": float(r.points), "reason": r.reason, "scoring_version": r.scoring_version,
                         "date": r.operational_date.isoformat()} for r in today], "ledger_entry_count": len(rows)}


def pulse_history(session: Session, settings: Settings, days: int) -> dict:
    clock = clock_metadata(session, settings)
    end = date.fromisoformat(clock["operational_date"])
    start = end - timedelta(days=days - 1)
    rows = list(session.scalars(select(DailyPulse).where(DailyPulse.user_id == settings.user_id,
        DailyPulse.operational_date.between(start, end)).order_by(DailyPulse.occurred_at_utc, DailyPulse.created_at)))
    grouped = defaultdict(list)
    for row in rows:
        grouped[row.operational_date].append(row)
    points = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        group = grouped.get(day, [])
        from .pulse_state import fold_pulses
        row = fold_pulses(group)
        points.append({"date": day.isoformat(), "mood": row.mood if row else None,
                       "energy": row.energy if row else None, "stress": row.stress if row else None,
                       "context_tag": row.context_tag if row else None, "timing": row.timing if row else None,
                       "pulse_id": row.pulse_id if row else None,
                       "occurred_at": ensure_aware(row.occurred_at_utc).isoformat() if row else None,
                       "submission_count": len(group), "revision": row.revision if row else 0,
                       "state": "observed" if row and any(getattr(row,k) is not None for k in ('mood','energy','stress')) else "unknown"})
    averages = {}
    for name in ("mood", "energy", "stress"):
        values = [p[name] for p in points if p[name] is not None]
        averages[name] = sum(values) / len(values) if values else None
    return {**clock, "window_days": days, "points": points, "observed_days": len(grouped), "averages": averages}


def trends(session: Session, settings: Settings, days: int = 30) -> dict:
    clock = clock_metadata(session, settings)
    end = date.fromisoformat(clock["operational_date"])
    start = end - timedelta(days=days - 1)
    records = metric_records(session, settings, start, end)
    baselines = []
    grouped = defaultdict(list)
    for point in records:
        if point["is_current"] and isinstance(point["value"], (int, float)):
            grouped[(point["name"], point["measurement_source"], point["unit"], point.get('source_partition'))].append(point)
    for (name, source, unit, partition), points in grouped.items():
        previous = [p for p in points if p["date"] != end.isoformat()]
        # No regime-blind percentage claims: expose a descriptive median only.
        baselines.append({"name": name, "source": source, "unit": unit, "source_partition":partition,
                          "median": median([p["value"] for p in previous]) if previous else None,
                          "observed_days": len({p["date"] for p in points}), "expected_days": days,
                          "comparison_valid": False, "reason": "Descriptive window; comparability is not established."})
    return {**clock, "series": records, "coverage_days": len({p["date"] for p in records}),
            "window_days": days, "baselines": baselines}


def today_data(session: Session, settings: Settings) -> dict:
    clock = clock_metadata(session, settings)
    day = date.fromisoformat(clock["operational_date"])
    history = pulse_history(session, settings, 7)
    latest = history["points"][-1]
    recent = metric_records(session, settings, day-timedelta(days=7), day)
    activity_events = list(session.scalars(select(Event).where(Event.user_id == settings.user_id,
        Event.operational_date.between(day-timedelta(days=6),day), Event.privacy_class != 'local_only')))
    rhythm = []
    for pulse in history['points']:
        dated = [r for r in recent if r['date'] == pulse['date']]
        records = {name: preferred_measurement(dated, name) for name in ['steps','sleep_duration','time_in_bed','focused_minutes']}
        events = [e for e in activity_events if e.operational_date.isoformat() == pulse['date']]
        rhythm.append({'date': pulse['date'], **{name: record['value'] if record else None for name,record in records.items()},
            'energy':pulse['energy'], 'completed_activities':sum(1 for e in events if e.event_type.startswith('completion.')
            and e.payload.get('status') == 'completed' and e.payload.get('evidence')) if events else None})
    numeric_sleep = [r for r in recent if r['is_current'] and r['name'] in {'sleep_duration','time_in_bed'}
                     and isinstance(r['value'], (int,float)) and r['unit'] == 'hours']
    from .health_observations import sleep_sessions
    now = datetime.fromisoformat(clock['server_now_utc'])
    sessions = sleep_sessions(session, settings, now-timedelta(days=7), now)
    for r in sessions:
        from ..time_policy import policy_date_for
        r['date'] = policy_date_for(datetime.fromisoformat(r['observed_at']),clock['timezone'],settings).isoformat()
    device = [r for r in numeric_sleep if r['measurement_source'] in {'pulshealth','apple_health','mi_fitness','health'}]
    pool = sessions or device or numeric_sleep
    latest_sleep = max(pool, key=lambda r: (r['observed_at'], r['name'] == 'sleep_duration'), default=None)
    if latest_sleep:
        age = max(0, (now-datetime.fromisoformat(latest_sleep['observed_at'])).total_seconds()/3600)
        latest_sleep = {**latest_sleep, 'age_hours': round(age,1), 'stale': age>36,
            'measurement_label': 'Time in Bed' if latest_sleep['name']=='time_in_bed' else 'Sleep duration',
            'source_label': latest_sleep.get('source_label') or ('Apple Health' if latest_sleep['source']=='pulshealth' else latest_sleep['source'])}
    preferences = routine_preferences(session, settings)
    load = context_load_for_date(session, settings, day)
    observed = [k for k,v in load['components'].items() if v is not None]
    missing=[name for name in ('energy','stress','mood') if latest.get(name) is None]
    known=[name for name in ('mood','energy','stress') if latest.get(name) is not None]
    summary = 'Recorded today: '+', '.join(known)+'.' if known else 'No mood, energy or stress ratings recorded today.'
    if missing:
        summary+=' Still to rate: '+', '.join(missing)+'. These are optional self-reports, not band measurements. Answer in Daily Pulse or your ChatGPT Assistant.'
        prior=next((point for point in reversed(history['points'][:-1]) if any(point.get(k) is not None for k in ('mood','energy','stress'))),None)
        if prior and not known:
            summary+=' Previous ratings ('+prior['date']+') are kept in history, not copied into today.'
    if latest_sleep:
        summary += ' Latest sleep record: '+str(round(latest_sleep['value'],2))+' hours '+latest_sleep['measurement_label'].lower()+'.'
    else:
        summary += ' No recent sleep record has reached Core.'
    if not observed:
        summary += ' There is not enough evidence for a context score.'
    return {**clock, "metrics": metric_records(session, settings, day, day),
            'latest_sleep': latest_sleep, 'daily_context': summary, 'routine': preferences, 'weekly_rhythm': rhythm,
            "commitments": [c for c in commitment_records(session, settings, active_only=True)
                            if c['pillar'] in preferences['active_pillars']+['personal']],
            "daily_pulse": latest if latest["pulse_id"] else None,
            "pulse_revision": latest['revision'],
            "context_load": load, **communication_links(session, settings),
            "telegram_url": f"https://t.me/{settings.telegram_bot_username}" if getattr(settings, "telegram_bot_username", None) else "https://web.telegram.org/"}
