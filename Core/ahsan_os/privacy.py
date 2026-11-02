from __future__ import annotations

import re
from typing import Any

from .schemas import PrivacyClass


_LOCAL_ONLY_PATTERNS = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\b(?:local[ -]only|stay\s+local|keep\s+(?:this\s+)?local)\b",
        r"\b(?:masturbat\w*|porn\w*|sexual\s+urge\w*|intimate\s+detail\w*)\b",
        r"\b(?:bank\s+account|card\s+number|account\s+number|transaction\s+description)\b",
    )
]

_SENSITIVE_PATTERNS = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\b(?:private|secret|confidential|don't\s+save|do\s+not\s+save)\b",
        r"\b(?:medical\s+record|medication|diagnosis)\b",
        r"\b(?:relationship\s+detail|family\s+conflict)\b",
    )
]

_SEVERITY = {
    PrivacyClass.NON_SENSITIVE: 0,
    PrivacyClass.AGGREGATE_ONLY: 1,
    PrivacyClass.SENSITIVE: 2,
    PrivacyClass.LOCAL_ONLY: 3,
}


def deterministic_privacy(text: str) -> PrivacyClass:
    if any(pattern.search(text) for pattern in _LOCAL_ONLY_PATTERNS):
        return PrivacyClass.LOCAL_ONLY
    if any(pattern.search(text) for pattern in _SENSITIVE_PATTERNS):
        return PrivacyClass.SENSITIVE
    return PrivacyClass.NON_SENSITIVE


def private_journal_privacy(text: str) -> PrivacyClass:
    """Owner-approved encrypted journals may retain non-graphic reflection.

    This narrowly scoped disposition does not change Telegram/general logging,
    explicit local-only instructions, financial identifiers or vault secret checks.
    """
    matches = [pattern for pattern in _LOCAL_ONLY_PATTERNS if pattern.search(text)]
    reflection_pattern = r"\b(?:masturbat\w*|porn\w*|sexual\s+urge\w*|intimate\s+detail\w*)\b"
    if any(pattern.pattern != reflection_pattern for pattern in matches):
        return PrivacyClass.LOCAL_ONLY
    if matches:
        return PrivacyClass.SENSITIVE
    return deterministic_privacy(text)


def combine_privacy(*classes: PrivacyClass | str | None) -> PrivacyClass:
    normalized: list[PrivacyClass] = []
    for item in classes:
        if item is None:
            continue
        try:
            normalized.append(PrivacyClass(item))
        except ValueError:
            normalized.append(PrivacyClass.SENSITIVE)
    return max(normalized or [PrivacyClass.SENSITIVE], key=_SEVERITY.get)


def cloud_safe_payload(payload: dict[str, Any], privacy_class: PrivacyClass) -> dict[str, Any]:
    """Remove raw narrative before any sensitive payload reaches a cloud JSON column."""
    if privacy_class is PrivacyClass.NON_SENSITIVE:
        return payload
    safe_identifier = re.compile(r"^[a-z0-9_.-]{1,128}$")
    # Corrections are validated numeric fields, not a route for narrative leakage.
    field, value = payload.get("corrected_field"), payload.get("corrected_value")
    if isinstance(field, str) and safe_identifier.fullmatch(field) and isinstance(value, (int, float)) and not isinstance(value, bool):
        safe = {"safe_summary": "Approved numeric measurement corrected.", field: value,
                "corrected_field": field, "corrected_value": value,
                "revision": int(payload.get("revision", 1))}
        metric_id = payload.get("corrected_metric_id")
        if isinstance(metric_id, str) and re.fullmatch(r"[a-f0-9-]{36}", metric_id):
            safe["corrected_metric_id"] = metric_id
        return safe
    metric_names = [
        str(value) for value in payload.get("metric_names", [])
        if safe_identifier.fullmatch(str(value))
    ]
    fact_predicates = [
        str(value) for value in payload.get("fact_predicates", [])
        if safe_identifier.fullmatch(str(value))
    ]
    requested_action = payload.get("requested_action")
    if requested_action is not None and not safe_identifier.fullmatch(str(requested_action)):
        requested_action = None
    activity = {}
    if payload.get('status') in {'planned','started','completed'} and payload.get('pillar') in {'business','work','health','learning','ca_studies','personal'}:
        activity = {'status': payload['status'], 'pillar': payload['pillar']}
        evidence = payload.get('evidence')
        if isinstance(evidence, str) and re.fullmatch(r'[a-f0-9]{64}', evidence):
            activity.update(evidence=evidence, evidence_kind='self_reported')
        if isinstance(payload.get('measured'), bool):
            activity['measured'] = payload['measured']
    if privacy_class is PrivacyClass.AGGREGATE_ONLY:
        health_type_identifier = re.compile(r"^HK[A-Za-z0-9]{1,126}$")
        health_types = sorted(
            {
                str(value)
                for value in payload.get("health_types", [])
                if health_type_identifier.fullmatch(str(value))
            }
        )[:256]
        safe_metrics = []
        for item in payload.get("metrics", []):
            if not isinstance(item, dict) or not safe_identifier.fullmatch(str(item.get("name", ""))):
                continue
            value = item.get("value")
            if isinstance(value, str) and not re.fullmatch(
                r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})", value
            ):
                value = None
            if value is not None and not isinstance(value, (str, int, float)):
                value = None
            safe_metrics.append(
                {
                    "name": str(item["name"]),
                    "value": value,
                    "unit": str(item.get("unit", ""))[:32],
                    "start": str(item.get("start", ""))[:40],
                    "end": str(item.get("end", ""))[:40],
                }
            )
        counts = payload.get("counts") if isinstance(payload.get("counts"), dict) else {}
        safe_counts = {
            str(key)[:64]: int(value)
            for key, value in counts.items()
            if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 200_000
        }
        sleep_counts = (
            payload.get("sleep_category_counts")
            if isinstance(payload.get("sleep_category_counts"), dict)
            else {}
        )
        safe_sleep_counts = {
            str(key): int(value)
            for key, value in sleep_counts.items()
            if safe_identifier.fullmatch(str(key))
            and isinstance(value, int)
            and not isinstance(value, bool)
            and 0 <= value <= 200_000
        }
        batch_id = str(payload.get("batch_id", ""))
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", batch_id):
            batch_id = ""
        return {
            "safe_summary": "Approved health aggregates received.",
            "metric_names": metric_names or [item["name"] for item in safe_metrics],
            "metrics": safe_metrics,
            "source_kind": "device" if payload.get("source_kind") == "device" else "aggregate",
            "batch_id": batch_id or None,
            "reason": str(payload.get("reason", ""))[:32] or None,
            "counts": safe_counts,
            "health_types": health_types,
            "sleep_category_counts": safe_sleep_counts,
            "raw_samples_persisted": False,
        }
    return {
        **activity,
        "safe_summary": "Sensitive entry captured for local delivery.",
        "metric_names": metric_names,
        "fact_predicates": fact_predicates,
        "requires_confirmation": bool(payload.get("requires_confirmation", False)),
        "requested_action": requested_action,
        "source_kind": payload.get("source_kind") if payload.get("source_kind") in {"telegram_text", "telegram_voice_transcript"} else "telegram",
    }
