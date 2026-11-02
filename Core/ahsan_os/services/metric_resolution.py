"""Canonical, owner-scoped metric views. Originals remain immutable evidence."""
from __future__ import annotations

from datetime import date, datetime
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Event, Metric
from ..operational_time import ensure_aware
from .lifecycle import archived_ids

ALIASES = {"step_count": "steps", "sleep_hours": "sleep_duration",
    "self_reported_sleep_duration": "sleep_duration", "ca_lecture_parts": "lecture_parts",
    "ca_lecture_parts_completed": "lecture_parts", "lecture_parts_completed": "lecture_parts",
    "weight": "body_weight", "weight_kg": "body_weight",
    "study.lecture_parts": "lecture_parts", "ca_studies.lecture_parts": "lecture_parts"}
PILLAR_ALIASES = {"study": "ca_studies", "studies": "ca_studies", "ca": "ca_studies",
    "health_and_body": "health", "health and body": "health"}

def normalize_measurement(row: dict) -> dict:
    original_name, original_unit = row["name"], row.get("unit")
    normalized_name = re.sub(r'[^a-z0-9.]+', '_', original_name.lower()).strip('_')
    name = ALIASES.get(normalized_name, normalized_name)
    pillar = PILLAR_ALIASES.get(row.get('pillar'), row.get('pillar'))
    if name == 'lecture_parts':
        pillar = 'ca_studies'
    elif name in {'steps', 'sleep_duration', 'time_in_bed', 'body_weight', 'lean_body_mass', 'state_of_mind_valence'}:
        pillar = 'health'
    if pillar in {'business','work'} and '.' not in name:
        name = pillar + '.' + name
    value, unit = row["value"], original_unit
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if name in {"sleep_duration", "time_in_bed"}:
            converted = hours(value, unit or ("hours" if original_name == "sleep_hours" else None))
            if converted is not None:
                value, unit = converted, "hours"
        elif name == "steps" and unit in (None, "count", "step", "steps"):
            unit = "steps"
        elif name == 'lecture_parts' and unit in (None, 'part', 'parts', 'count'):
            unit = 'parts'
        elif name in {'body_weight', 'lean_body_mass'} and (unit or '').lower() in {'lb', 'lbs', 'pound', 'pounds'}:
            value, unit = value * 0.45359237, 'kg'
    return {**row, "name": name, "unit": unit, "value": value,
        "original_name": original_name, "original_unit": original_unit,
        "pillar": pillar, "normalization_version": 2,
        "approximate": 'approx' in (original_unit or '').lower()}

def preferred_measurement(rows: list[dict], name: str) -> dict | None:
    candidates = [r for r in rows if r["name"] == name and r["is_current"] and isinstance(r["value"], (int, float))]
    # Corrections retain measurement_source; they must not turn a device series into self-report.
    device_sources = {"pulshealth", "apple_health", "health", "mi_fitness"}
    return max(candidates, key=lambda r: (r["measurement_source"] in device_sources,
        r.get('source_label')=='Mi Fitness',r["observed_at"]), default=None)


def resolve_metrics(session: Session, user_id: str, start: date, end: date,
                    *, watermark: datetime | None = None, include_archived: bool = False) -> list[dict]:
    query = select(Metric, Event).join(Event, Metric.event_id == Event.event_id).where(
        Event.user_id == user_id, Event.privacy_class != "local_only",
        Metric.operational_date.between(start, end))
    changes = select(Event).where(Event.user_id == user_id,
        Event.supersedes_event_id.is_not(None), Event.privacy_class != "local_only")
    if not include_archived:
        hidden=archived_ids(session,user_id,watermark)
        if hidden:
            query=query.where(Event.event_id.not_in(hidden))
            changes=changes.where(Event.event_id.not_in(hidden))
    if watermark is not None:
        query = query.where(Event.created_at <= watermark, Metric.created_at <= watermark)
        changes = changes.where(Event.created_at <= watermark)
    children = {}
    for event in session.scalars(changes.order_by(Event.created_at, Event.event_id)):
        children.setdefault(event.supersedes_event_id, []).append(event)
    result = []
    for metric, original in session.execute(query.order_by(Metric.created_at, Metric.metric_id)):
        value = float(metric.value_number) if metric.value_number is not None else metric.value_text
        evidence, observed, confidence = original, metric.time_end_utc, float(metric.confidence)
        cursor = original
        seen = {original.event_id}
        while candidates := children.get(cursor.event_id):
            change = candidates[-1]
            if change.event_id in seen:
                break
            seen.add(change.event_id)
            payload = change.payload
            # A correction can target one metric in a multi-metric health event.
            if payload.get("corrected_metric_id") in (None, metric.metric_id):
                replacement = payload.get(metric.metric_name)
                if replacement is None and payload.get("metric_name", payload.get("name")) == metric.metric_name:
                    replacement = payload.get("value_number", payload.get("value"))
                if isinstance(replacement, (int, float)) and not isinstance(replacement, bool):
                    # A correction changes the value, not when the original measurement occurred.
                    value, confidence = replacement, 1.0
                    evidence = change
            cursor = change
        source = metric.source if evidence.event_id == original.event_id else evidence.source
        row = {"date": metric.operational_date.isoformat(), "name": metric.metric_name,
               "value": value, "unit": metric.unit, "source": source,
               "measurement_source": metric.source, "confidence": confidence,
               "metric_id": metric.metric_id, "event_id": evidence.event_id,
               "original_event_id": original.event_id,
               "revision": int(cursor.payload.get("revision", 1)),
               "pillar": original.payload.get("pillar") or original.event_type.split(".")[0],
               "start_at": ensure_aware(metric.time_start_utc).isoformat(),
               "received_at": ensure_aware(metric.created_at).isoformat(),
               "provenance": metric.provenance or {},
               "source_partition": (metric.provenance or {}).get('source_partition'),
               "source_label": (metric.provenance or {}).get('source_label'),
               "observed_at": ensure_aware(observed).isoformat(), "is_current": not (metric.provenance or {}).get('withdrawn_at')}
        result.append(row)
        if evidence.event_id != original.event_id:
            result.append({**row, "value": float(metric.value_number) if metric.value_number is not None else metric.value_text,
                           "source": metric.source, "event_id": original.event_id, "is_current": False})
    result = [normalize_measurement(row) for row in result]
    latest = {}
    for row in result:
        if row["is_current"]:
            key = (row["date"], row["name"], row["measurement_source"], row.get('source_partition'), row["unit"], row['pillar'])
            if key in latest:
                latest[key]["is_current"] = False
            latest[key] = row
    return result


def hours(value: float, unit: str | None) -> float | None:
    factor = {"hours": 1, "hour": 1, "h": 1, "minutes": 1 / 60,
              "minute": 1 / 60, "min": 1 / 60, "seconds": 1 / 3600, "s": 1 / 3600}.get(re.sub(r'\s*\(approx\.?\)\s*', '', (unit or '').lower()).strip())
    return value * factor if factor is not None else None
