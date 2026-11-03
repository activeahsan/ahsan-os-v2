from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Commitment, Event, Fact, Metric, ProjectionOutbox
from ..operational_time import ensure_aware, policy_date_for
from ..privacy import cloud_safe_payload
from ..schemas import EventCreate, Interpretation, PrivacyClass
from ..settings import Settings


def canonical_hash(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def find_event(session: Session, source: str, source_event_id: str, user_id: str) -> Event | None:
    from .message_channel import source_name
    source=source_name(source)
    return session.scalar(
        select(Event).where(Event.user_id==user_id,Event.source == source, Event.source_event_id == source_event_id)
    )


def create_event(session: Session, data: EventCreate, settings: Settings) -> tuple[Event, bool]:
    from .message_channel import source_name
    if source_name(data.source)!=data.source:data=data.model_copy(update={'source':source_name(data.source)})
    from .owner_lock import lock_owner
    profile=lock_owner(session, settings.user_id)
    existing = find_event(session, data.source, data.source_event_id,settings.user_id)
    if existing:
        return existing, False

    occurred = ensure_aware(data.occurred_at_utc).astimezone(timezone.utc)
    from ..time_policy import version_at,activation
    definition={'effective_at':activation(settings).isoformat() if activation(settings) else None,
        'reporting_timezone':settings.reporting_timezone}
    pinned=(profile.profile_data or {}).get('time_policy_definition')
    if pinned and pinned!=definition:
        raise ValueError('Time policy is pinned by recorded data; do not reset or rebase it')
    if version_at(occurred,settings)==2 and not pinned:
        profile.profile_data={**profile.profile_data,'time_policy_definition':definition}
    original=session.get(Event,data.supersedes_event_id) if data.supersedes_event_id else None
    if original and original.user_id!=settings.user_id:raise ValueError('Correction owner mismatch')
    event = Event(
        user_id=settings.user_id,
        source=data.source,
        source_event_id=data.source_event_id,
        event_type=data.event_type,
        occurred_at_utc=occurred,
        source_timezone=data.source_timezone,
        operational_timezone=original.operational_timezone if original else data.operational_timezone,
        operational_date=original.operational_date if original else policy_date_for(
            occurred,
            data.operational_timezone,
            settings,
        ),
        time_policy_version=original.time_policy_version if original else version_at(occurred,settings),
        privacy_class=data.privacy_class.value,
        payload=cloud_safe_payload(data.payload, data.privacy_class),
        confidence=Decimal(str(data.confidence)),
        schema_version=settings.schema_version,
        supersedes_event_id=data.supersedes_event_id,
    )
    session.add(event)
    session.flush()
    # Canonical awards must not depend on whether an external projection succeeds.
    from .scoring import award_for_event
    award_for_event(session, event)
    return event, True


def queue_projection(
    session: Session,
    *,
    event_id: str | None,
    target: str,
    job_type: str,
    payload: dict[str, Any],
    dedupe_key: str,
    user_id: str | None = None,
) -> ProjectionOutbox:
    if target=='telegram':
        from ..settings import get_settings
        payload={**payload,'notification_channel':payload.get('notification_channel',get_settings().notification_channel)}
    existing = session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.dedupe_key == dedupe_key))
    if existing:
        return existing
    owner = user_id
    if event_id:
        event = session.get(Event, event_id)
        owner = event.user_id if event else None
    job = ProjectionOutbox(
        user_id=owner,
        event_id=event_id,
        target=target,
        job_type=job_type,
        payload=payload,
        dedupe_key=dedupe_key,
    )
    session.add(job)
    session.flush()
    return job


def apply_interpretation(
    session: Session,
    event: Event,
    interpretation: Interpretation,
) -> dict[str, list[str]]:
    fact_ids: list[str] = []
    metric_ids: list[str] = []
    commitment_ids: list[str] = []
    privacy = PrivacyClass(event.privacy_class)

    for item in interpretation.facts:
        if privacy in {PrivacyClass.SENSITIVE, PrivacyClass.LOCAL_ONLY}:
            # Sensitive facts stay inside the encrypted envelope. Only predicate names
            # may appear in cloud metadata.
            continue
        fact_value = {
            key: value
            for key, value in {
                "text": item.value_text,
                "number": item.value_number,
                "boolean": item.value_boolean,
            }.items()
            if value is not None
        }
        if not fact_value:
            continue
        fact = Fact(
            event_id=event.event_id,
            subject=item.subject,
            predicate=item.predicate,
            value=fact_value,
            source=event.source,
            confidence=Decimal(str(item.confidence)),
        )
        session.add(fact)
        session.flush()
        fact_ids.append(fact.fact_id)

    for item in interpretation.metrics:
        # Intimate metrics are local-only even if the model supplied a numeric value.
        if privacy is PrivacyClass.LOCAL_ONLY:
            continue
        # Sensitive narratives may yield only numeric aggregates. Free-form text
        # values are never considered an approved cloud aggregate.
        if privacy in {PrivacyClass.SENSITIVE, PrivacyClass.AGGREGATE_ONLY} and item.value_number is None:
            continue
        if privacy in {PrivacyClass.SENSITIVE,PrivacyClass.AGGREGATE_ONLY}:
            from .actions import METRICS
            from .metric_resolution import normalize_measurement
            normalized=normalize_measurement({'name':item.name,'value':item.value_number,'unit':item.unit,
                'pillar':event.payload.get('pillar','unknown')})
            approved={name for values in METRICS.values() for name in values} | {
                'body_weight','lean_body_mass','heart_rate_avg','heart_rate_min','heart_rate_max','time_in_bed'}
            approved |= {p+'.'+name for p in ('business','work') for name in METRICS[p]}
            if normalized['name'] not in approved:
                continue
            item=item.model_copy(update={'name':normalized['name'],'unit':normalized['unit'],
                'value_number':normalized['value']})
        start = ensure_aware(item.time_start or event.occurred_at_utc).astimezone(timezone.utc)
        end = ensure_aware(item.time_end or start).astimezone(timezone.utc)
        fingerprint = canonical_hash(
            {
                "name": item.name,
                "number": item.value_number,
                "text": item.value_text,
                "unit": item.unit,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "source": event.source,
            }
        )
        existing = session.scalar(
            select(Metric).where(
                Metric.metric_name == item.name,
                Metric.source == event.source,
                Metric.time_start_utc == start,
                Metric.time_end_utc == end,
                Metric.payload_hash == fingerprint,
            )
        )
        if existing:
            metric_ids.append(existing.metric_id)
            continue
        metric = Metric(
            event_id=event.event_id,
            metric_name=item.name,
            value_number=Decimal(str(item.value_number)) if item.value_number is not None else None,
            value_text=item.value_text,
            unit=item.unit,
            source=event.source,
            time_start_utc=start,
            time_end_utc=end,
            operational_date=event.operational_date,
            confidence=Decimal(str(item.confidence)),
            payload_hash=fingerprint,
        )
        session.add(metric)
        session.flush()
        metric_ids.append(metric.metric_id)

    for item in interpretation.commitments:
        if privacy is not PrivacyClass.NON_SENSITIVE:
            continue
        status = item.status
        if item.requires_confirmation and status != "proposed":
            status = "proposed"
        commitment = Commitment(
            event_id=event.event_id,
            title=item.title,
            pillar=item.pillar,
            status=status,
            scheduled_start_utc=(
                ensure_aware(item.scheduled_start).astimezone(timezone.utc)
                if item.scheduled_start
                else None
            ),
            scheduled_end_utc=(
                ensure_aware(item.scheduled_end).astimezone(timezone.utc)
                if item.scheduled_end
                else None
            ),
        )
        session.add(commitment)
        session.flush()
        commitment_ids.append(commitment.commitment_id)
        if (
            commitment.status == "confirmed"
            and commitment.scheduled_start_utc is not None
            and commitment.scheduled_end_utc is not None
        ):
            queue_projection(
                session,
                event_id=event.event_id,
                target="calendar",
                job_type="calendar_upsert",
                payload={"commitment_id": commitment.commitment_id},
                dedupe_key=f"calendar:{commitment.commitment_id}:r{commitment.revision}",
            )

    for target in ("dashboard", "sheets", "obsidian"):
        queue_projection(
            session,
            event_id=event.event_id,
            target=target,
            job_type="event_projection",
            payload={"event_id": event.event_id},
            dedupe_key=f"event:{event.event_id}:{target}",
        )

    return {
        "facts": fact_ids,
        "metrics": metric_ids,
        "commitments": commitment_ids,
    }
