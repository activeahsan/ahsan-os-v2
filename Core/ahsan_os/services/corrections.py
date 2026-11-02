from __future__ import annotations

from datetime import timezone
import math

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Event, Metric, Profile, SheetCorrection, utc_now
from ..operational_time import ensure_aware
from ..schemas import EventCreate, PrivacyClass, SheetCorrectionIn
from ..settings import Settings
from .event_store import canonical_hash, create_event, queue_projection


class CorrectionConflict(ValueError):
    pass


def apply_sheet_correction(
    session: Session,
    correction: SheetCorrectionIn,
    settings: Settings,
    *, source: str = "google_sheets_correction",
) -> tuple[SheetCorrection, Event | None, bool]:
    fingerprint = canonical_hash({"owner": settings.user_id, **correction.model_dump(mode="json")})
    existing = session.get(SheetCorrection, correction.correction_id)
    if existing:
        if existing.new_value.get("request_hash") != fingerprint:
            raise CorrectionConflict("Correction ID already used for a different request")
        event = session.scalar(select(Event).where(Event.source == source,
            Event.source_event_id == f"{settings.user_id}:{correction.correction_id}"))
        return existing, event, False

    session.execute(select(Profile).where(Profile.user_id == settings.user_id).with_for_update()).first()
    metric = session.get(Metric, correction.target_record_id)
    target_id = metric.event_id if metric else correction.target_record_id
    target = session.scalar(select(Event).where(Event.event_id == target_id,
        Event.user_id == settings.user_id).with_for_update())
    if target is None or target.privacy_class == "local_only":
        raise ValueError("Target record is unavailable")
    # Lock the original root, including when the caller selected a later revision.
    root = target
    seen = {root.event_id}
    while root.supersedes_event_id:
        parent = session.scalar(select(Event).where(Event.event_id == root.supersedes_event_id,
            Event.user_id == settings.user_id).with_for_update())
        if parent is None or parent.event_id in seen:
            raise CorrectionConflict("Invalid correction chain")
        seen.add(parent.event_id)
        root = parent
    target = root
    seen = {root.event_id}
    while child := session.scalar(select(Event).where(Event.supersedes_event_id == target.event_id,
            Event.user_id == settings.user_id).order_by(Event.created_at.desc()).limit(1)):
        if child.event_id in seen:
            raise CorrectionConflict("Invalid correction chain")
        seen.add(child.event_id)
        target = child
    allowed = {m.metric_name for m in session.scalars(select(Metric).where(Metric.event_id == root.event_id))}
    allowed.update(k for k, v in root.payload.items() if isinstance(v, (int, float)) and not isinstance(v, bool))
    allowed -= {"revision", "xp", "schema_version", "confidence", "user_id"}
    field = metric.metric_name if metric and correction.field in {"value", "value_number", metric.metric_name} else correction.field
    if field not in allowed or (metric and field != metric.metric_name):
        raise ValueError("This field is not an editable numeric measurement")
    value = correction.new_value
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError as exc:
            raise ValueError("Correction requires a numeric value") from exc
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or abs(value) > 1_000_000_000:
        raise ValueError("Invalid numeric value")
    if field in {"mood", "energy", "stress"} and not 0 <= value <= 10:
        raise ValueError("Rating must be between zero and ten")
    if field not in {"net_finance", "profit"} and value < 0:
        raise ValueError("Measurement cannot be negative")

    row = SheetCorrection(
        correction_id=correction.correction_id,
        target_record_id=correction.target_record_id,
        field=correction.field,
        new_value={"value": value, "request_hash": fingerprint},
        reason="User correction; narrative reason remains in the submitted source.",
        effective_at=ensure_aware(correction.effective_at).astimezone(timezone.utc),
        revision=correction.revision,
    )
    session.add(row)
    session.flush()

    current_revision = int(target.payload.get("revision", 1))
    if correction.revision != current_revision:
        row.status = "conflict"
        row.error = f"revision mismatch: expected {current_revision}, received {correction.revision}"
        row.processed_at = utc_now()
        return row, None, True

    payload = dict(target.payload)
    payload[field] = value
    payload["corrected_field"] = field
    payload["corrected_value"] = value
    if metric:
        payload["corrected_metric_id"] = metric.metric_id
    payload["revision"] = current_revision + 1
    payload["correction_reason"] = "Explicit user correction"
    corrected, created = create_event(
        session,
        EventCreate(
            source=source,
            source_event_id=f"{settings.user_id}:{correction.correction_id}",
            event_type=f"{target.event_type}.corrected",
            occurred_at_utc=correction.effective_at,
            source_timezone=target.operational_timezone,
            operational_timezone=target.operational_timezone,
            privacy_class=PrivacyClass(target.privacy_class),
            payload=payload,
            confidence=1.0,
            supersedes_event_id=target.event_id,
        ),
        settings,
    )
    corrected.operational_date = root.operational_date
    row.status = "processed"
    row.error = None
    row.processed_at = utc_now()
    if created:
        for projection in ("dashboard", "sheets", "obsidian"):
            queue_projection(
                session,
                event_id=corrected.event_id,
                target=projection,
                job_type="correction_projection",
                payload={"event_id": corrected.event_id, "correction_id": row.correction_id},
                dedupe_key=f"correction:{settings.user_id}:{row.correction_id}:{projection}",
            )
    return row, corrected, True
