from __future__ import annotations

from datetime import timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import ConnectionStatus, Metric, Profile, utc_now
from ..operational_time import active_timezone
from ..schemas import EventCreate, ExtractedMetric, HealthIngest, Interpretation, PrivacyClass
from ..settings import Settings
from .event_store import apply_interpretation, canonical_hash, create_event


def ingest_health(session: Session, submission: HealthIngest, settings: Settings) -> tuple[str, bool]:
    connection = session.get(ConnectionStatus, "apple_health")
    if connection is None:
        connection = ConnectionStatus(integration="apple_health", status="unknown")
        session.add(connection)
    connection.last_attempt_at = submission.attempted_at.astimezone(timezone.utc)
    connection.manual_intervention_required = submission.manual_intervention_required
    profile = session.get(Profile, settings.user_id)
    operational_timezone = active_timezone(
        profile.operational_timezone if profile else settings.operational_timezone,
        profile.travel_timezone if profile else None,
        profile.travel_until if profile else None,
        submission.attempted_at,
    )
    timezone_mismatch = submission.timezone != operational_timezone

    if submission.failure_category:
        connection.status = "stale"
        connection.failure_category = submission.failure_category
        connection.details = {"metrics_received": 0}
        connection.updated_at = utc_now()
        session.flush()
        return "failure_recorded", False

    occurred = max((metric.end_at for metric in submission.metrics), default=submission.attempted_at)
    event, created = create_event(
        session,
        EventCreate(
            source="apple_health",
            source_event_id=submission.submission_id,
            event_type="health.daily_aggregates",
            occurred_at_utc=occurred,
            source_timezone=submission.timezone,
            operational_timezone=operational_timezone,
            privacy_class=PrivacyClass.AGGREGATE_ONLY,
            payload={
                "metric_names": [metric.name for metric in submission.metrics],
                "source_kind": "device",
            },
            confidence=1.0,
        ),
        settings,
    )
    if created:
        interpretation = Interpretation(
            event_type="health.daily_aggregates",
            privacy_class=PrivacyClass.AGGREGATE_ONLY,
            safe_summary="Apple Health daily aggregates received.",
            assistant_reply="Health sync received.",
            metrics=[
                ExtractedMetric(
                    name=item.name,
                    value_number=float(item.value) if isinstance(item.value, (float, int)) else None,
                    value_text=str(item.value) if isinstance(item.value, str) else None,
                    unit=item.unit,
                    time_start=item.start_at,
                    time_end=item.end_at,
                    confidence=1.0,
                )
                for item in submission.metrics
            ],
        )
        apply_interpretation(session, event, interpretation)

    connection.status = "healthy"
    connection.last_success_at = submission.attempted_at.astimezone(timezone.utc)
    connection.failure_category = None
    connection.manual_intervention_required = False
    connection.details = {
        "source": "apple_health",
        "metrics_received": [metric.name for metric in submission.metrics],
        "submission_id": submission.submission_id,
        "reported_timezone": submission.timezone,
        "operational_timezone": operational_timezone,
        "timezone_mismatch_suggestion": timezone_mismatch,
    }
    connection.updated_at = utc_now()
    session.flush()
    return event.event_id, created


def has_sleep_for_operational_date(session: Session, target_date, user_id: str | None = None) -> bool:
    from .metric_resolution import resolve_metrics
    if user_id is None:
        return False
    return any(r['name']=='sleep_duration' and r['is_current'] and r['value'] is not None
               for r in resolve_metrics(session,user_id,target_date,target_date))
