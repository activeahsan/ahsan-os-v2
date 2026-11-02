from __future__ import annotations

import base64
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..models import EncryptedEnvelope, Event, ProjectionOutbox, utc_now
from ..schemas import ContextObservationIn, EventCreate, PrivacyClass, SyncAck, SyncPush
from ..settings import Settings
from .event_store import create_event, queue_projection
from .behavioral import record_context_observation
from .private_memory import upsert_private_document


def pull_for_windows(session: Session, limit: int = 100, *, settings: Settings | None = None) -> dict[str, Any]:
    envelopes = list(
        session.scalars(
            select(EncryptedEnvelope)
            .where(
                EncryptedEnvelope.recipient_type == 'windows',
                EncryptedEnvelope.user_id == settings.user_id if settings else True,
                EncryptedEnvelope.status.in_(
                    ["awaiting_windows", "awaiting_windows_reply_delivered", "processing_failed"]
                )
            )
            .order_by(EncryptedEnvelope.received_at)
            .limit(limit)
        )
    )
    jobs = list(
        session.scalars(
            select(ProjectionOutbox)
            .where(
                ProjectionOutbox.target == "obsidian",
                or_(ProjectionOutbox.user_id == settings.user_id,
                    ProjectionOutbox.event_id.in_(select(Event.event_id).where(Event.user_id==settings.user_id)),
                    ProjectionOutbox.payload['envelope_id'].as_string().in_(select(EncryptedEnvelope.envelope_id).where(EncryptedEnvelope.user_id==settings.user_id))) if settings else True,
                ProjectionOutbox.status == "pending",
                ProjectionOutbox.available_at <= utc_now(),
            )
            .order_by(ProjectionOutbox.created_at)
            .limit(limit)
        )
    )
    if settings:
        envelopes = [e for e in envelopes if e.user_id == settings.user_id]
        if settings.cloud_vault_materialization_enabled:
            jobs = []  # Only one canonical materialization writer after cutover.
    for envelope in envelopes:
        envelope.attempts += 1
    session.flush()
    event_lookup = {
        event.event_id: event
        for event in session.scalars(
            select(Event).where(Event.event_id.in_([job.event_id for job in jobs if job.event_id]),Event.user_id==settings.user_id if settings else True)
        )
    }
    return {
        "envelopes": [
            {
                "envelope_id": item.envelope_id,
                "source": item.source,
                "source_event_id": item.source_event_id,
                "ciphertext_b64": base64.b64encode(item.ciphertext).decode("ascii"),
                "checksum": item.checksum,
                "received_at": item.received_at.isoformat(),
                "expires_at": item.expires_at.isoformat(),
                "privacy_class": item.privacy_class,
            }
            for item in envelopes
        ],
        "projection_jobs": [
            {
                "job_id": item.job_id,
                "job_type": item.job_type,
                "event_id": item.event_id,
                "payload": item.payload,
                "event": (
                    {
                        "event_id": event_lookup[item.event_id].event_id,
                        "event_type": event_lookup[item.event_id].event_type,
                        "operational_date": event_lookup[item.event_id].operational_date.isoformat(),
                        "source": event_lookup[item.event_id].source,
                        "privacy_class": event_lookup[item.event_id].privacy_class,
                        "payload": event_lookup[item.event_id].payload,
                        "confidence": float(event_lookup[item.event_id].confidence),
                        "supersedes_event_id": event_lookup[item.event_id].supersedes_event_id,
                    }
                    if item.event_id in event_lookup
                    else None
                ),
            }
            for item in jobs
        ],
    }


def acknowledge_windows_delivery(session: Session, ack: SyncAck, *, settings: Settings | None = None) -> dict[str, int]:
    deleted = completed = 0
    for envelope_id in set(ack.envelope_ids):
        envelope = session.get(EncryptedEnvelope, envelope_id)
        if envelope and envelope.recipient_type == 'windows' and (not settings or envelope.user_id == settings.user_id):
            session.delete(envelope)
            deleted += 1
    for job_id in set(ack.projection_job_ids):
        job = session.get(ProjectionOutbox, job_id)
        if job and job.target == "obsidian" and not (settings and settings.cloud_vault_materialization_enabled):
            job.status = "completed"
            job.completed_at = utc_now()
            completed += 1
    session.flush()
    return {"envelopes_deleted": deleted, "projections_completed": completed}


def requeue_obsidian_health_projections(session: Session) -> int:
    jobs = list(
        session.scalars(
            select(ProjectionOutbox)
            .join(Event, ProjectionOutbox.event_id == Event.event_id)
            .where(
                ProjectionOutbox.target == "obsidian",
                Event.source == "pulshealth",
                Event.event_type == "health.daily_aggregates",
            )
        )
    )
    for job in jobs:
        job.status = "pending"
        job.available_at = utc_now()
        job.locked_at = None
        job.completed_at = None
        job.last_error = None
    session.flush()
    return len(jobs)


def push_from_obsidian(session: Session, push: SyncPush, settings: Settings) -> dict[str, Any]:
    accepted: list[str] = []
    conflicts: list[dict[str, Any]] = []
    for record in push.records:
        if record.record_type == "private_document":
            payload = record.payload
            try:
                content = str(payload["content"])
                occurred_at = payload.get("occurred_at")
                source_created_at = payload.get("source_created_at")
                # The path is never retained.  A keyed/private index only
                # needs a stable provenance hash for conflict and evidence
                # checks.
                import hashlib

                path_hash = hashlib.sha256(record.source_path.encode("utf-8")).hexdigest()
                row, created = upsert_private_document(
                    session,
                    settings,
                    document_id=record.record_id,
                    source="obsidian",
                    source_event_id=record.record_id,
                    content=content,
                    revision=record.revision,
                    checksum=payload.get("checksum"),
                    source_path_hash=path_hash,
                    document_type=str(payload.get("document_type", "note")),
                    occurred_at=occurred_at,
                    source_created_at=source_created_at,
                )
                accepted.append(record.record_id)
            except Exception as exc:
                conflicts.append({"record_id": record.record_id, "reason": str(exc)[:240]})
            continue
        if record.record_type == "coaching_context":
            payload = record.payload
            try:
                occurred_at = datetime.fromisoformat(str(payload["occurred_at"]).replace("Z", "+00:00"))
                data = ContextObservationIn(
                    factor_key=payload["factor_key"],
                    intensity=payload.get("intensity", "unknown"),
                    occurred_at=occurred_at,
                    source_created_at=payload.get("source_created_at"),
                    source="obsidian",
                    source_reference=record.record_id,
                    evidence_hash=payload["evidence_hash"],
                    confidence=payload.get("confidence", 1.0),
                )
            except (KeyError, ValueError, TypeError) as exc:
                conflicts.append({"record_id": record.record_id, "reason": "invalid privacy-safe coaching context"})
                continue
            record_context_observation(session, data, settings)
            accepted.append(record.record_id)
            continue
        existing = session.scalar(
            select(Event)
            .where(
                Event.source == "obsidian",
                or_(
                    Event.source_event_id == record.record_id,
                    Event.source_event_id.like(f"{record.record_id}:r%"),
                ),
            )
            .order_by(Event.created_at.desc())
            .limit(1)
        )
        existing_revision = int(existing.payload.get("revision", 0)) if existing else 0
        if record.revision <= existing_revision:
            if record.revision == existing_revision and existing.payload == record.payload:
                accepted.append(record.record_id)
                continue
            conflicts.append(
                {
                    "record_id": record.record_id,
                    "local_revision": record.revision,
                    "core_revision": existing_revision,
                    "reason": "revision conflict",
                }
            )
            queue_projection(
                session,
                event_id=existing.event_id if existing else None,
                target="obsidian",
                job_type="conflict_note",
                payload=conflicts[-1],
                dedupe_key=f"obsidian-conflict:{record.record_id}:{record.revision}:{existing_revision}",
            )
            continue

        source_event_id = record.record_id if existing is None else f"{record.record_id}:r{record.revision}"
        payload = dict(record.payload)
        payload.update(
            {
                "revision": record.revision,
                "source_path": record.source_path,
                "record_type": record.record_type,
            }
        )
        event, _ = create_event(
            session,
            EventCreate(
                source="obsidian",
                source_event_id=source_event_id,
                event_type=f"obsidian.{record.record_type}",
                occurred_at_utc=datetime.now(timezone.utc),
                source_timezone=settings.operational_timezone,
                operational_timezone=settings.operational_timezone,
                privacy_class=PrivacyClass.NON_SENSITIVE,
                payload=payload,
                confidence=1.0,
                supersedes_event_id=existing.event_id if existing else None,
            ),
            settings,
        )
        accepted.append(record.record_id)
        for target in ("dashboard", "sheets"):
            queue_projection(
                session,
                event_id=event.event_id,
                target=target,
                job_type="obsidian_writeback",
                payload={"event_id": event.event_id},
                dedupe_key=f"obsidian:{event.event_id}:{target}",
            )
    session.flush()
    return {"accepted": accepted, "conflicts": conflicts}
