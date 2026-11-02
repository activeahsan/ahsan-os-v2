"""Bounded history and evidence shared by owner-authorized interfaces."""
from __future__ import annotations

import base64
import binascii
import json
from datetime import date, datetime

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from ..models import Event
from ..operational_time import ensure_aware
from ..privacy import cloud_safe_payload
from ..schemas import PrivacyClass
from .metric_resolution import resolve_metrics
from .lifecycle import archived_ids, lifecycle_states


def serialize_event(event: Event) -> dict:
    return {"event_id": event.event_id, "event_type": event.event_type, "source": event.source,
            "operational_date": event.operational_date.isoformat(), "privacy_class": event.privacy_class,
            "payload": {k:v for k,v in cloud_safe_payload(event.payload, PrivacyClass(event.privacy_class)).items()
                        if not k.endswith('_ciphertext')},
            "confidence": float(event.confidence), "supersedes_event_id": event.supersedes_event_id,
            "created_at": ensure_aware(event.created_at).isoformat(),
            "occurred_at_utc": None if event.payload.get('occurrence_precision')=='date' else ensure_aware(event.occurred_at_utc).isoformat(),
            "occurrence_precision": event.payload.get('occurrence_precision','instant'),
            "occurred_on": event.payload.get('occurrence_date'),
            "operational_timezone": event.operational_timezone,
            "revision": int(event.payload.get("revision", 1))}


def list_events(session: Session, user_id: str, *, cursor: str | None = None, limit: int = 50,
                date_from: date | None = None, date_to: date | None = None,
                source: str | None = None, event_type: str | None = None, pillar: str | None = None, archived: bool = False) -> dict:
    query = select(Event).where(Event.user_id == user_id)
    hidden=archived_ids(session,user_id)
    query=query.where(Event.event_id.in_(hidden) if archived else Event.event_id.not_in(hidden))
    if date_from:
        query = query.where(Event.operational_date >= date_from)
    if date_to:
        query = query.where(Event.operational_date <= date_to)
    if date_from and date_to and date_to < date_from:
        raise ValueError("Invalid date range")
    if source:
        query = query.where(Event.source == source)
    if event_type:
        query = query.where(Event.event_type == event_type)
    if pillar:
        query = query.where(or_(Event.payload["pillar"].as_string() == pillar,
            Event.event_type.startswith({"ca_studies": "study", "ca": "study"}.get(pillar, pillar) + ".")))
    if cursor:
        try:
            timestamp, event_id = json.loads(base64.urlsafe_b64decode(cursor.encode()))
            timestamp = ensure_aware(datetime.fromisoformat(timestamp))
            if not isinstance(event_id, str) or len(event_id) > 36:
                raise ValueError()
        except (ValueError, TypeError, UnicodeError, binascii.Error) as exc:
            raise ValueError("Invalid history cursor") from exc
        query = query.where(or_(Event.created_at < timestamp,
            and_(Event.created_at == timestamp, Event.event_id < event_id)))
    rows = list(session.scalars(query.order_by(Event.created_at.desc(), Event.event_id.desc()).limit(limit + 1)))
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        next_cursor = base64.urlsafe_b64encode(json.dumps([ensure_aware(last.created_at).isoformat(), last.event_id]).encode()).decode()
    return {"events": [serialize_event(e) for e in rows[:limit]], "next_cursor": next_cursor, "limit": limit}


def event_evidence(session: Session, user_id: str, event_id: str) -> dict:
    event = session.get(Event, event_id)
    if event is None or event.user_id != user_id:
        raise LookupError("Record not found")
    root, seen = event, {event.event_id}
    while root.supersedes_event_id:
        parent = session.get(Event, root.supersedes_event_id)
        if parent is None or parent.user_id != user_id or parent.event_id in seen:
            break
        seen.add(parent.event_id)
        root = parent
    chain = [root]
    seen = {root.event_id}
    while child := session.scalar(select(Event).where(Event.user_id == user_id,
            Event.supersedes_event_id == chain[-1].event_id).order_by(Event.created_at.desc()).limit(1)):
        if child.event_id in seen:
            break
        chain.append(child)
        seen.add(child.event_id)
    state=lifecycle_states(session,user_id).get(root.event_id,{'archived':False,'revision':0})
    return {"record": serialize_event(event), "latest_record": serialize_event(chain[-1]), "lifecycle":state,
            "revisions": [serialize_event(e) for e in chain],
            "metrics": [r for r in resolve_metrics(session, user_id, root.operational_date, root.operational_date,include_archived=True)
                        if r["original_event_id"] == root.event_id],
            "local_content_available_in_browser": False}
