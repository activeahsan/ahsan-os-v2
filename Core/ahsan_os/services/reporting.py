from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import (
    ConnectionStatus,
    Commitment,
    CalendarLink,
    ContextObservation,
    DailyPulse,
    Event,
    Metric,
    Profile,
    ReportPeriod,
    ReportRevision,
    Regime,
    XPLedger,
    utc_now,
)
from ..operational_time import active_timezone, ensure_aware, operational_date_for
from ..settings import Settings
from .behavioral import SCORING_VERSION, context_load_for_date
from .event_store import canonical_hash, queue_projection
from .metric_resolution import resolve_metrics


REPORT_MODEL_VERSION = "quantitative-report-v2"


def weekly_window(reference_operational_date: date) -> tuple[date, date]:
    """Return the most recently closed Saturday-Friday window."""
    # Python weekday: Monday=0, Friday=4, Saturday=5, Sunday=6.
    days_since_friday = (reference_operational_date.weekday() - 4) % 7
    period_end = reference_operational_date - timedelta(days=days_since_friday or 7)
    return period_end - timedelta(days=6), period_end


def first_sunday_after(period_end: date) -> date:
    return period_end + timedelta(days=((6 - period_end.weekday()) % 7) or 7)


def _active_timezone(session: Session, settings: Settings, now_utc: datetime) -> str:
    profile = session.get(Profile, settings.user_id)
    return active_timezone(
        profile.operational_timezone if profile else settings.operational_timezone,
        profile.travel_timezone if profile else None,
        profile.travel_until if profile else None,
        now_utc,
    )


def ensure_weekly_period(session: Session, settings: Settings, now_utc: datetime | None = None) -> ReportPeriod:
    now_utc = (now_utc or utc_now()).astimezone(timezone.utc)
    from ..time_policy import version_at
    if version_at(now_utc,settings)==2:
        from .report_periods_v2 import ensure_period
        return ensure_period(session,settings,'weekly',now_utc)
    timezone_name = _active_timezone(session, settings, now_utc)
    operational_today = operational_date_for(now_utc, timezone_name, settings.operational_day_cutoff_hour)
    period_start, period_end = weekly_window(operational_today)
    existing = session.scalar(
        select(ReportPeriod).where(
            ReportPeriod.user_id == settings.user_id,
            ReportPeriod.period_type == "weekly",
            ReportPeriod.period_start == period_start,
            ReportPeriod.period_end == period_end,
        )
    )
    if existing:
        return existing
    local_cutoff = datetime.combine(
        period_end + timedelta(days=1),
        time(settings.operational_day_cutoff_hour),
        ZoneInfo(timezone_name),
    )
    publication = datetime.combine(
        period_end + timedelta(days=2),
        time(17, 0),
        ZoneInfo(timezone_name),
    )
    row = ReportPeriod(
        user_id=settings.user_id,
        period_type="weekly",
        period_start=period_start,
        period_end=period_end,
        operational_timezone=timezone_name,
        cutoff_hour=settings.operational_day_cutoff_hour,
        event_watermark_utc=local_cutoff.astimezone(timezone.utc),
        state="snapshot_locked",
        local_context_status="missing",
        enrichment_deadline=publication.astimezone(timezone.utc) + timedelta(days=7),
    )
    session.add(row)
    session.flush()
    return row


def ensure_calendar_period(
    session: Session,
    settings: Settings,
    *,
    period_type: str,
    period_start: date,
    period_end: date,
    timezone_name: str,
    now_utc: datetime,
) -> ReportPeriod:
    existing = session.scalar(
        select(ReportPeriod).where(
            ReportPeriod.user_id == settings.user_id,
            ReportPeriod.period_type == period_type,
            ReportPeriod.period_start == period_start,
            ReportPeriod.period_end == period_end,
        )
    )
    if existing:
        return existing
    publication = datetime.combine(first_sunday_after(period_end), time(17, 0), ZoneInfo(timezone_name))
    row = ReportPeriod(
        user_id=settings.user_id,
        period_type=period_type,
        period_start=period_start,
        period_end=period_end,
        operational_timezone=timezone_name,
        cutoff_hour=settings.operational_day_cutoff_hour,
        event_watermark_utc=datetime.combine(period_end + timedelta(days=1), time(settings.operational_day_cutoff_hour), ZoneInfo(timezone_name)).astimezone(timezone.utc),
        state="quantitative_ready",
        local_context_status="missing",
        enrichment_deadline=publication.astimezone(timezone.utc) + timedelta(days=7),
    )
    session.add(row)
    session.flush()
    return row


def _metric_summary(metrics: list[dict]) -> dict[str, Any]:
    values: dict[str, list[float]] = defaultdict(list)
    sources: dict[str, set[str]] = defaultdict(set)
    observed_days: dict[str, set[str]] = defaultdict(set)
    for metric in metrics:
        if not metric['is_current'] or not isinstance(metric['value'], (int, float)):
            continue
        key = '|'.join([metric['name'], metric['measurement_source'], metric['unit'] or 'unknown'])
        if metric.get('source_partition'):
            key += '|'+metric['source_partition']
        values[key].append(float(metric['value']))
        sources[key].add(metric['measurement_source'])
        observed_days[key].add(metric['date'])
    return {
        name: {
            "total": round(sum(series), 2),
            "average": round(sum(series) / len(series), 2),
            "median": round(median(series), 2),
            "observations": len(series),
            "coverage_days": len(observed_days[name]),
            "sources": sorted(sources[name]),
        }
        for name, series in values.items()
    }


def _build_report_inputs(session: Session, report: ReportPeriod) -> dict[str, Any]:
    event_query = select(Event).where(
        Event.user_id == report.user_id,
        Event.operational_date.between(report.period_start, report.period_end),
    )
    if report.event_watermark_utc:
        event_query = event_query.where(Event.created_at <= report.event_watermark_utc)
    if report.policy_meta:
        from .report_periods_v2 import bounds
        a,b=bounds(report)
        event_query=event_query.where(Event.occurred_at_utc>=a,Event.occurred_at_utc<b)
    events = list(session.scalars(event_query.order_by(Event.operational_date, Event.created_at)))
    event_ids = [item.event_id for item in events]
    metrics = resolve_metrics(session, report.user_id, report.period_start, report.period_end, watermark=report.event_watermark_utc)
    pulses = list(
        session.scalars(
            select(DailyPulse).where(
                DailyPulse.user_id == report.user_id,
                DailyPulse.operational_date.between(report.period_start, report.period_end),
                DailyPulse.created_at <= report.event_watermark_utc if report.event_watermark_utc else True,
            )
        )
    )
    observations = list(
        session.scalars(
            select(ContextObservation).where(
                ContextObservation.user_id == report.user_id,
                ContextObservation.operational_date.between(report.period_start, report.period_end),
                ContextObservation.created_at <= report.event_watermark_utc if report.event_watermark_utc else True,
            )
        )
    )
    xp = list(
        session.scalars(
            select(XPLedger).join(Event, Event.event_id == XPLedger.event_id).where(Event.user_id == report.user_id, XPLedger.operational_date.between(report.period_start, report.period_end), XPLedger.created_at <= report.event_watermark_utc if report.event_watermark_utc else True)
        )
    )
    event_counts = Counter(item.event_type.split(".", 1)[0] for item in events)
    source_counts = Counter(item.source for item in events)
    from .pulse_state import fold_pulses
    pulse_groups = defaultdict(list)
    for item in pulses:
        pulse_groups[item.operational_date].append(item)
    pulses = [fold_pulses(group) for group in pulse_groups.values()]
    pulse_days = {item.operational_date for item in pulses}
    mood_values = [item.mood for item in pulses if item.mood is not None]
    energy_values = [item.energy for item in pulses if item.energy is not None]
    stress_values = [item.stress for item in pulses if item.stress is not None]
    context_counts = Counter(item.factor_key for item in observations)
    daily_context = []
    settings_like = type("ReportSettings", (), {"user_id": report.user_id})
    # context_load_for_date only needs user_id after the report has been snapshotted.
    period_days = (report.period_end - report.period_start).days + 1
    for offset in range(period_days if period_days <= 31 else 0):
        target = report.period_start + timedelta(days=offset)
        daily_context.append({"date": target.isoformat(), **context_load_for_date(session, settings_like, target, watermark=report.event_watermark_utc)})
    mutable = _mutable_input_snapshot(session, report)
    content = {
        "period": {
            "type": report.period_type,
            "start": report.period_start.isoformat(),
            "end": report.period_end.isoformat(),
            "timezone": report.operational_timezone,
            "cutoff_hour": report.cutoff_hour,
            "time_policy": report.policy_meta,
            "event_watermark_utc": report.event_watermark_utc.isoformat() if report.event_watermark_utc else None,
        },
        "summary": {
            "event_count": len(events),
            "event_counts": dict(event_counts),
            "source_counts": dict(source_counts),
            "xp_total": round(sum(float(item.points) for item in xp), 2),
            "pulse_coverage_days": len(pulse_days),
            "mood_average": round(sum(mood_values) / len(mood_values), 1) if mood_values else None,
            "energy_average": round(sum(energy_values) / len(energy_values), 1) if energy_values else None,
            "stress_average": round(sum(stress_values) / len(stress_values), 1) if stress_values else None,
        },
        "metrics": _metric_summary(metrics),
        "commitments": mutable['commitments'],
        "calendar": mutable['calendar'],
        "regimes": mutable['regimes'],
        "snapshot_warnings": mutable['warnings'],
        "context": {
            "abstract_labels": dict(context_counts),
            "daily_load": daily_context,
            "local_context_status": report.local_context_status,
        },
        "coverage": {
            "events": len({item.operational_date for item in events}) / period_days,
            "daily_pulse": len(pulse_days) / period_days,
            "warning": "Missing days remain unknown and are not converted to zero." if len(pulse_days) < period_days else None,
        },
        "interpretation_rules": {
            "causal_claims": False,
            "weekend_after_cutoff_excluded": True,
            "local_context_missing": report.local_context_status != "complete",
        },
    }
    from .report_comparison import freeze_comparison
    content['comparison']=freeze_comparison(session,report,content)
    return content


def _mutable_input_snapshot(session: Session, report: ReportPeriod) -> dict[str, Any]:
    """Capture safe fields only; never pretend a later mutable row is historical evidence."""
    cutoff = ensure_aware(report.event_watermark_utc or _report_cutoff_utc(report))
    rows = list(session.scalars(select(Commitment).join(Event, Event.event_id == Commitment.event_id).where(
        Event.user_id == report.user_id, Event.privacy_class != 'local_only',
        Commitment.created_at <= cutoff)))
    commitments, calendar, warnings = [], [], []
    for row in rows:
        event = session.get(Event, row.event_id)
        scheduled_day = (operational_date_for(ensure_aware(row.scheduled_start_utc), report.operational_timezone,
                         report.cutoff_hour) if row.scheduled_start_utc else None)
        if not (report.period_start <= event.operational_date <= report.period_end or
                scheduled_day is not None and report.period_start <= scheduled_day <= report.period_end):
            continue
        if ensure_aware(row.updated_at) > cutoff:
            warnings.append({'category': 'commitment_history_unavailable', 'record_id': row.commitment_id})
            continue
        commitments.append({'commitment_id': row.commitment_id, 'event_id': row.event_id,
            'pillar': row.pillar, 'status': row.status, 'revision': row.revision,
            'scheduled_start_utc': ensure_aware(row.scheduled_start_utc).isoformat() if row.scheduled_start_utc else None,
            'scheduled_end_utc': ensure_aware(row.scheduled_end_utc).isoformat() if row.scheduled_end_utc else None,
            'evidence_event_id': row.evidence_event_id})
        for link in session.scalars(select(CalendarLink).where(CalendarLink.commitment_id == row.commitment_id)):
            if link.last_synced_at and ensure_aware(link.last_synced_at) <= cutoff:
                calendar.append({'commitment_id': row.commitment_id, 'google_event_id': link.google_event_id,
                                 'last_synced_at': ensure_aware(link.last_synced_at).isoformat()})
            else:
                warnings.append({'category': 'calendar_history_unavailable', 'record_id': row.commitment_id})
    regimes = []
    for row in session.scalars(select(Regime).where(Regime.user_id == report.user_id,
            Regime.start_date <= report.period_end,
            (Regime.end_date.is_(None) | (Regime.end_date >= report.period_start)), Regime.created_at <= cutoff)):
        if ensure_aware(row.updated_at) > cutoff:
            warnings.append({'category': 'regime_history_unavailable', 'record_id': row.regime_id})
        else:
            regimes.append({'regime_id': row.regime_id, 'type': row.regime_type, 'status': row.status,
                'start': row.start_date.isoformat(), 'end': row.end_date.isoformat() if row.end_date else None,
                'revision': row.revision})
    return {'commitments': commitments, 'calendar': calendar, 'regimes': regimes, 'warnings': warnings}


def build_report_content(session: Session, report: ReportPeriod) -> dict[str, Any]:
    # Serialize concurrent snapshot creation on PostgreSQL. Return a detached copy so
    # enrichment cannot mutate the frozen JSON through an ORM reference.
    session.scalar(select(ReportPeriod).where(ReportPeriod.report_id == report.report_id)
                   .with_for_update().execution_options(populate_existing=True))
    if report.input_snapshot is None:
        previous = _latest_revision(session, report.report_id)
        content = json.loads(json.dumps(previous.content)) if previous else _build_report_inputs(session, report)
        report.input_snapshot = content
        report.snapshot_hash = canonical_hash(content)
        report.snapshot_locked_at = utc_now()
        session.flush()
    return json.loads(json.dumps(report.input_snapshot))


def _latest_revision(session: Session, report_id: str) -> ReportRevision | None:
    return session.scalar(
        select(ReportRevision)
        .where(ReportRevision.report_id == report_id)
        .order_by(ReportRevision.revision_number.desc())
        .limit(1)
    )


def _report_cutoff_utc(report: ReportPeriod) -> datetime:
    if report.policy_meta:
        from .report_periods_v2 import bounds
        return bounds(report)[1]
    return datetime.combine(
        report.period_end + timedelta(days=1),
        time(report.cutoff_hour),
        ZoneInfo(report.operational_timezone),
    ).astimezone(timezone.utc)


def publish_report(
    session: Session,
    report: ReportPeriod,
    *,
    revision_type: str = "quantitative",
    change_summary: str = "Initial quantitative report.",
) -> ReportRevision:
    session.scalar(select(ReportPeriod).where(ReportPeriod.report_id == report.report_id).with_for_update())
    previous = _latest_revision(session, report.report_id)
    if revision_type == 'enriched' and previous is not None:
        # Preserve every frozen quantitative input; only eligible local features may be appended.
        content = json.loads(json.dumps(previous.content))
        eligible = list(session.scalars(select(ContextObservation).where(
            ContextObservation.user_id == report.user_id, ContextObservation.source == 'obsidian',
            ContextObservation.operational_date.between(report.period_start, report.period_end),
            ContextObservation.source_created_at_utc <= _report_cutoff_utc(report))))
        content['context']['local_features'] = [{'category': row.factor_key, 'intensity': row.intensity,
            'date': row.operational_date.isoformat(), 'evidence_hash': row.evidence_hash} for row in eligible]
        content['context']['local_context_status'] = report.local_context_status
        content['interpretation_rules']['local_context_missing'] = report.local_context_status != 'complete'
    else:
        content = build_report_content(session, report)
    input_hash = canonical_hash(content)
    existing = session.scalar(
        select(ReportRevision).where(
            ReportRevision.report_id == report.report_id,
            ReportRevision.input_hash == input_hash,
        )
    )
    if existing:
        return existing
    previous = _latest_revision(session, report.report_id)
    revision = ReportRevision(
        report_id=report.report_id,
        revision_number=1 if previous is None else previous.revision_number + 1,
        revision_type=revision_type,
        input_hash=input_hash,
        content=content,
        change_summary=change_summary,
        local_context_status=report.local_context_status,
        model_version=REPORT_MODEL_VERSION,
        scoring_version=SCORING_VERSION,
    )
    session.add(revision)
    report.state = "published_enriched" if revision_type == "enriched" else "published_quantitative"
    report.published_at = report.published_at or utc_now()
    report.updated_at = utc_now()
    session.flush()
    from .report_narrative import narrative_for_revision
    revision.narrative = narrative_for_revision(revision)
    return revision


def serialize_report(session: Session, report: ReportPeriod) -> dict[str, Any]:
    revisions = list(
        session.scalars(
            select(ReportRevision)
            .where(ReportRevision.report_id == report.report_id)
            .order_by(ReportRevision.revision_number.desc())
        )
    )
    latest = revisions[0] if revisions else None
    return {
        "report_id": report.report_id,
        "period_type": report.period_type,
        "period_start": report.period_start.isoformat(),
        "period_end": report.period_end.isoformat(),
        "state": report.state,
        "local_context_status": report.local_context_status,
        "published_at": report.published_at.isoformat() if report.published_at else None,
        "latest_revision": serialize_revision(latest) if latest else None,
        "revision_count": len(revisions),
    }


def serialize_revision(revision: ReportRevision | None) -> dict[str, Any] | None:
    if revision is None:
        return None
    from .report_narrative import narrative_for_revision
    from .report_coaching import coaching_for_revision
    return {
        'coaching_review':coaching_for_revision(revision),
        'narrative': revision.narrative or narrative_for_revision(revision),
        "revision_id": revision.revision_id,
        "revision_number": revision.revision_number,
        "revision_type": revision.revision_type,
        "change_summary": revision.change_summary,
        "local_context_status": revision.local_context_status,
        "model_version": revision.model_version,
        "scoring_version": revision.scoring_version,
        "published_at": revision.published_at.isoformat(),
        "content": revision.content,
    }


def process_report_schedule(session: Session, settings: Settings, now_utc: datetime | None = None) -> int:
    now_utc = ensure_aware(now_utc or utc_now()).astimezone(timezone.utc)
    timezone_name = _active_timezone(session, settings, now_utc)
    local_now = now_utc.astimezone(ZoneInfo(timezone_name))
    changed = 0
    from ..time_policy import version_at
    if version_at(now_utc,settings)==2:
        from .report_periods_v2 import transition_periods,ensure_period
        transition_periods(session,settings)
        for kind in ('weekly','monthly','annual'):ensure_period(session,settings,kind,now_utc)
    else:
        ensure_weekly_period(session, settings, now_utc)
        previous_month_end = local_now.date().replace(day=1) - timedelta(days=1)
        ensure_calendar_period(session, settings, period_type="monthly",
            period_start=previous_month_end.replace(day=1), period_end=previous_month_end,
            timezone_name=timezone_name, now_utc=now_utc)
        previous_year = local_now.year - 1
        ensure_calendar_period(session, settings, period_type="annual",
            period_start=date(previous_year, 1, 1), period_end=date(previous_year, 12, 31),
            timezone_name=timezone_name, now_utc=now_utc)

    # Process older queued windows too. Comparing full instants allows a missed
    # Sunday job to catch up on Monday morning, rather than waiting until 17:00.
    pending = list(session.scalars(select(ReportPeriod).where(
        ReportPeriod.user_id == settings.user_id,
        ReportPeriod.state.in_(["collecting", "snapshot_locked", "quantitative_ready"])
    ).order_by(ReportPeriod.period_end)))
    for report in pending:
        if now_utc < _report_cutoff_utc(report):
            continue
        from .report_periods_v2 import publication_at
        publication=publication_at(report)
        if publication and now_utc<publication:continue
        if report.input_snapshot is None:
            build_report_content(session, report)
            changed += 1
        if report.state in {"snapshot_locked","collecting"}:
            report.state = "quantitative_ready"
        publication = publication or datetime.combine(first_sunday_after(report.period_end), time(17, 0),
                                       ZoneInfo(report.operational_timezone)).astimezone(timezone.utc)
        if now_utc < publication:
            continue
        # Publication does not depend on Windows availability.
        published_revision = publish_report(session, report)
        if settings.cloud_vault_enabled and settings.cloud_vault_materialization_enabled:
            queue_projection(session,event_id=None,user_id=settings.user_id,target='obsidian',job_type='report_mirror',
                payload={'report_id':report.report_id,'revision_id':published_revision.revision_id},
                dedupe_key='report-mirror:'+published_revision.revision_id)
        from .accountability import cutover
        if not cutover(settings,now_utc):
            from .report_coaching import coaching_for_revision
            text = coaching_for_revision(_latest_revision(session, report.report_id))['text']
            queue_projection(session, event_id=None, user_id=settings.user_id, target="telegram", job_type="weekly_report_ready",
                payload={"chat_id": settings.telegram_allowed_user_id, "text": text},
                dedupe_key=f"report:{report.report_id}:published")
        changed += 1

    open_reports = list(session.scalars(select(ReportPeriod).where(
        ReportPeriod.user_id == settings.user_id,
        ReportPeriod.state.in_(["published_quantitative", "published_enriched"]))))
    latest_weekly_start = max((r.period_start for r in open_reports if r.period_type == "weekly"), default=None)
    for item in open_reports:
        next_week_published = (item.period_type == "weekly" and latest_weekly_start is not None
                               and latest_weekly_start > item.period_start)
        if next_week_published or (item.enrichment_deadline and now_utc >= ensure_aware(item.enrichment_deadline)):
            item.state = "closed"
            item.closed_at = now_utc
            item.updated_at = now_utc
            changed += 1
            continue
        # Backfill snapshot metadata from an existing immutable revision, never
        # rebuild historical numbers from today's mutable tables.
        build_report_content(session, item)
        obsidian_context = session.scalar(select(func.count()).select_from(ContextObservation).where(
            ContextObservation.user_id == item.user_id, ContextObservation.source == "obsidian",
            ContextObservation.operational_date.between(item.period_start, item.period_end),
            ContextObservation.source_created_at_utc <= _report_cutoff_utc(item))) or 0
        if obsidian_context:
            previous = _latest_revision(session, item.report_id)
            item.local_context_status = "complete"
            revision = publish_report(session, item, revision_type="enriched",
                change_summary="Added privacy-safe local context recorded inside the original report window.")
            if previous is None or previous.revision_id != revision.revision_id:
                changed += 1
    session.flush()
    return changed
