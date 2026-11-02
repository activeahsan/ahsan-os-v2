from __future__ import annotations

import hashlib
import json
import math
import random
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (
    AnalysisRun,
    ContextObservation,
    DailyPulse,
    FactorAttribution,
    FactorDefinition,
    Metric,
    Profile,
    Regime,
    ResearchSource,
    utc_now,
)
from ..operational_time import active_timezone, ensure_aware, policy_date_for
from ..schemas import ContextObservationIn, DailyPulseIn, RegimeCreate
from ..settings import Settings
from .event_store import canonical_hash
from .metric_resolution import resolve_metrics, preferred_measurement


MODEL_VERSION = "behavioral-ridge-v2"
SCORING_VERSION = "context-load-v1"

CONTEXT_WEIGHTS = {
    "sleep_circadian_disruption": 25,
    "energy_depletion": 15,
    "perceived_stress": 15,
    "workload_schedule_disruption": 15,
    "illness_life_event_burden": 15,
    "recovery_movement": 10,
    "eating_hydration_regularity": 5,
}

ALLOWED_CONTEXT_FACTORS = {
    "major_life_event",
    "bereavement_context",
    "interpersonal_stress",
    "financial_stress",
    "illness_self_reported",
    "work_conflict",
    "acute_schedule_disruption",
    "context_unspecified",
}

ABSTRACT_CONTEXT_PATTERNS = {
    "bereavement_context": (r"\bbereavement\b", r"\bgrie(?:f|ving)\b", r"\bpassed away\b", r"\bdied\b"),
    "illness_self_reported": (r"\b(?:ill|sick|fever|unwell)\b",),
    "interpersonal_stress": (r"\b(?:argument|relationship conflict|fight)\b",),
    "financial_stress": (r"\b(?:financial stress|money stress|cash pressure)\b",),
    "work_conflict": (r"\b(?:manager conflict|work conflict|workplace conflict|criticism)\b",),
    "acute_schedule_disruption": (r"\b(?:power outage|schedule disruption|unexpected shift|travel delay)\b",),
}


def infer_abstract_context(text: str) -> list[str]:
    return [
        factor
        for factor, patterns in ABSTRACT_CONTEXT_PATTERNS.items()
        if any(re.search(pattern, text, re.IGNORECASE) for pattern in patterns)
    ]

RESEARCH_SOURCES = [
    {
        "source_id": "ema-design-review-2021",
        "title": "A Systematic Review of Momentary Assessment Designs for Mood and Anxiety Symptoms",
        "url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC8165285/",
        "evidence_type": "systematic_review",
        "population": "Adults in ecological momentary assessment studies",
        "relevance": "Daily assessment reduces retrospective recall bias and captures within-person variation.",
        "limitations": "Protocols and populations vary; this does not establish causal weights.",
    },
    {
        "source_id": "sleep-affect-review-2024",
        "title": "Monitoring Daily Sleep, Mood, and Affect Using Digital Technologies and Wearables",
        "url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC11280943/",
        "evidence_type": "systematic_review",
        "population": "Naturalistic daily sleep and affect studies",
        "relevance": "Supports temporal sleep-affect candidates and keeping subjective and device measures separate.",
        "limitations": "Associations are heterogeneous and often bidirectional.",
    },
    {
        "source_id": "n-of-1-causal-framework-2018",
        "title": "A Framework for N-of-1 Causal Inference",
        "url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC6087468/",
        "evidence_type": "methodology",
        "population": "N-of-1 study designs",
        "relevance": "Separates observational hypothesis discovery from experimental causal inference.",
        "limitations": "Observational tracking alone cannot prove individual causation.",
    },
]

FACTOR_DEFINITIONS = [
    ("sleep_circadian_disruption", "Sleep and circadian disruption", [1], ["pulshealth", "apple_health", "self_report"], ["illness", "shift", "travel"], True),
    ("energy_depletion", "Self-reported energy depletion", [0], ["daily_pulse"], ["sleep", "illness", "workload"], True),
    ("perceived_stress", "Self-reported stress", [0, 1], ["daily_pulse"], ["workload", "life_event", "financial_stress"], True),
    ("workload_schedule_disruption", "Workload and schedule disruption", [0], ["calendar", "telegram", "obsidian"], ["lead_availability", "travel"], False),
    ("illness_life_event_burden", "Illness or major life-event burden", [0, 1, 2], ["telegram", "obsidian"], ["sleep", "stress"], False),
    ("recovery_movement", "Recovery and movement", [0, 1], ["pulshealth", "apple_health", "self_report"], ["work_schedule", "illness"], True),
    ("eating_hydration_regularity", "Eating and hydration regularity", [0], ["self_report"], ["shift", "travel"], True),
    ("commercial_conditions", "Commercial and environmental conditions", [0], ["telegram", "sheets", "calendar"], ["working_time", "list_quality"], False),
]


def seed_behavioral_registry(session: Session) -> None:
    for item in RESEARCH_SOURCES:
        if session.get(ResearchSource, item["source_id"]) is None:
            session.add(ResearchSource(**item))
    for key, label, lags, sources, confounders, bidirectional in FACTOR_DEFINITIONS:
        existing = session.scalar(
            select(FactorDefinition).where(FactorDefinition.factor_key == key, FactorDefinition.version == 1)
        )
        if existing is None:
            session.add(
                FactorDefinition(
                    factor_key=key,
                    version=1,
                    label=label,
                    description=f"Candidate explanatory factor: {label.lower()}.",
                    expected_lags=lags,
                    allowed_sources=sources,
                    confounders=confounders,
                    bidirectional=bidirectional,
                    limitations="Population evidence selects this candidate; personal causal weight is not assumed.",
                    research_source_ids=[source["source_id"] for source in RESEARCH_SOURCES],
                )
            )
    session.flush()


def _active_timezone_for_user(session: Session, settings: Settings, at: datetime) -> str:
    profile = session.get(Profile, settings.user_id)
    return active_timezone(
        profile.operational_timezone if profile else settings.operational_timezone,
        profile.travel_timezone if profile else None,
        profile.travel_until if profile else None,
        at,
    )


def record_daily_pulse(session: Session, data: DailyPulseIn, settings: Settings) -> tuple[DailyPulse, bool]:
    from .permissions import require
    require(session, settings, 'explicit_logging')
    from .owner_lock import lock_owner
    from .pulse_state import effective_pulse, FIELDS
    lock_owner(session, settings.user_id)
    fields = data.fields if data.fields is not None else [key for key in FIELDS if getattr(data, key) is not None]
    existing = session.scalar(
        select(DailyPulse).where(
            DailyPulse.user_id == settings.user_id,
            DailyPulse.source_event_id == data.source_event_id,
        )
    )
    if existing:
        same = (ensure_aware(existing.occurred_at_utc) == ensure_aware(data.occurred_at)
                and existing.source_timezone == data.source_timezone
                and all(getattr(existing, key) == getattr(data, key)
                        for key in ('mood', 'energy', 'stress', 'timing', 'context_tag')))
        metadata = existing.submission_meta or {}
        if metadata:
            same = same and metadata.get('fields') == fields and metadata.get('prompt_id') == data.prompt_id
            same = same and (not data.intended_date or existing.operational_date == data.intended_date)
        if not same:
            raise ValueError('Submission conflict')
        return existing, False
    occurred = ensure_aware(data.occurred_at).astimezone(timezone.utc)
    timezone_name = _active_timezone_for_user(session, settings, occurred)
    day = data.intended_date or policy_date_for(occurred, timezone_name, settings)
    if day > utc_now().astimezone(ZoneInfo(timezone_name)).date():
        raise ValueError('Pulse date cannot be in the future')
    effective = effective_pulse(session, settings.user_id, day)
    revision = effective.revision if effective else 0
    if data.expected_revision is not None:
        if data.expected_revision > revision:
            raise ValueError('Pulse revision conflict')
        updates = list(session.scalars(select(DailyPulse).where(DailyPulse.user_id == settings.user_id,
            DailyPulse.operational_date == day).order_by(DailyPulse.created_at, DailyPulse.pulse_id)))
        changed = set()
        for previous in updates[data.expected_revision:]:
            changed.update((previous.submission_meta or {}).get('fields', [key for key in FIELDS if getattr(previous,key) is not None]))
        if changed.intersection(fields):
            raise ValueError('Pulse revision conflict; your draft is preserved')
    row = DailyPulse(
        user_id=settings.user_id,
        source_event_id=data.source_event_id,
        operational_date=day,
        occurred_at_utc=occurred,
        source_timezone=data.source_timezone,
        mood=data.mood,
        energy=data.energy,
        stress=data.stress,
        context_tag=data.context_tag,
        timing=data.timing,
        submission_meta={'fields': fields, 'revision': revision + 1, 'prompt_id': data.prompt_id,
            'time_policy_version':__import__('ahsan_os.time_policy',fromlist=['version_at']).version_at(occurred,settings)},
    )
    session.add(row)
    session.flush()
    if data.context_tag in ALLOWED_CONTEXT_FACTORS:
        record_context_observation(
            session,
            ContextObservationIn(
                factor_key=data.context_tag,
                intensity="unknown",
                occurred_at=occurred,
                source="daily_pulse",
                source_reference=data.source_event_id,
                evidence_hash=hashlib.sha256(data.source_event_id.encode()).hexdigest(),
                confidence=1.0,
            ),
            settings,
        )
    return row, True


def record_context_observation(
    session: Session,
    data: ContextObservationIn,
    settings: Settings,
) -> tuple[ContextObservation, bool]:
    existing = session.scalar(
        select(ContextObservation).where(
            ContextObservation.user_id == settings.user_id,
            ContextObservation.source == data.source,
            ContextObservation.source_reference == data.source_reference,
            ContextObservation.factor_key == data.factor_key,
        )
    )
    if existing:
        return existing, False
    occurred = ensure_aware(data.occurred_at).astimezone(timezone.utc)
    source_created = ensure_aware(data.source_created_at or data.occurred_at).astimezone(timezone.utc)
    timezone_name = _active_timezone_for_user(session, settings, occurred)
    row = ContextObservation(
        user_id=settings.user_id,
        factor_key=data.factor_key,
        intensity=data.intensity,
        operational_date=policy_date_for(occurred, timezone_name, settings),
        source=data.source,
        source_reference=data.source_reference,
        evidence_hash=data.evidence_hash,
        confidence=Decimal(str(data.confidence)),
        occurred_at_utc=occurred,
        source_created_at_utc=source_created,
    )
    session.add(row)
    session.flush()
    return row, True


def propose_regime(session: Session, data: RegimeCreate, settings: Settings) -> Regime:
    row = Regime(
        user_id=settings.user_id,
        regime_type=data.regime_type,
        start_date=data.start_date,
        end_date=data.end_date,
        status="proposed",
        explanation=data.explanation,
        comparison_effect=data.comparison_effect,
        source_event_ids=data.source_event_ids,
    )
    session.add(row)
    session.flush()
    return row


def decide_regime(session: Session, regime_id: str, approved: bool, settings: Settings) -> Regime:
    row = session.get(Regime, regime_id)
    if row is None or row.user_id != settings.user_id:
        raise LookupError("regime not found")
    if row.status not in {"proposed", "confirmed", "rejected"}:
        raise ValueError("regime cannot be changed in its current state")
    row.status = "confirmed" if approved else "rejected"
    row.revision += 1
    row.updated_at = utc_now()
    session.flush()
    return row


def context_load_for_date(session: Session, settings: Settings, target: date, *, watermark: datetime | None = None) -> dict[str, Any]:
    from .pulse_state import effective_pulse
    pulse = effective_pulse(session, settings.user_id, target, watermark=watermark)
    metrics = resolve_metrics(session, settings.user_id, target, target, watermark=watermark)
    observations = list(
        session.scalars(
            select(ContextObservation).where(
                ContextObservation.user_id == settings.user_id,
                ContextObservation.operational_date == target,
                ContextObservation.created_at <= watermark if watermark else True,
            )
        )
    )
    sleep = preferred_measurement([r for r in metrics if r['unit'] == 'hours'], "sleep_duration")
    step_record = preferred_measurement(metrics, "steps")
    sleep_hours = sleep['value'] if sleep else None
    steps = step_record['value'] if step_record else None
    factors: dict[str, float | None] = {
        "sleep_circadian_disruption": None if sleep_hours is None else min(1.0, abs(8.0 - sleep_hours) / 4.0),
        "energy_depletion": None if pulse is None or pulse.energy is None else (10 - pulse.energy) / 10,
        "perceived_stress": None if pulse is None or pulse.stress is None else pulse.stress / 10,
        "workload_schedule_disruption": None,
        "illness_life_event_burden": None,
        "recovery_movement": None if steps is None else max(0.0, min(1.0, (7000 - steps) / 7000)),
        "eating_hydration_regularity": None,
    }
    intensity_value = {"low": 0.33, "medium": 0.66, "high": 1.0}
    for item in observations:
        value = intensity_value.get(item.intensity)
        if value is None:
            continue
        if item.factor_key in {"illness_self_reported", "major_life_event", "bereavement_context", "interpersonal_stress", "financial_stress"}:
            factors["illness_life_event_burden"] = max(factors["illness_life_event_burden"] or 0, value)
        if item.factor_key in {"work_conflict", "acute_schedule_disruption"}:
            factors["workload_schedule_disruption"] = max(factors["workload_schedule_disruption"] or 0, value)

    observed_weight = sum(CONTEXT_WEIGHTS[key] for key, value in factors.items() if value is not None)
    coverage = observed_weight / 100
    score = None
    if coverage >= 0.70:
        score = round(
            sum(CONTEXT_WEIGHTS[key] * float(value) for key, value in factors.items() if value is not None)
            / observed_weight
            * 100,
            1,
        )
    return {
        "score": score,
        "coverage": round(coverage, 3),
        "components": factors,
        "mood": pulse.mood if pulse else None,
        "timing": pulse.timing if pulse else None,
    }


def evidence_stage(matched_days: int) -> tuple[str, int]:
    if matched_days < 7:
        return "observation_only", 20
    if matched_days < 21:
        return "possible_signal", 40
    if matched_days < 56:
        return "repeated_association", 65
    return "calibration_eligible", 100


def _solve(matrix: list[list[float]], vector: list[float]) -> list[float]:
    n = len(vector)
    augmented = [row[:] + [vector[index]] for index, row in enumerate(matrix)]
    for column in range(n):
        pivot = max(range(column, n), key=lambda row: abs(augmented[row][column]))
        if abs(augmented[pivot][column]) < 1e-9:
            return [0.0] * n
        augmented[column], augmented[pivot] = augmented[pivot], augmented[column]
        scale = augmented[column][column]
        augmented[column] = [value / scale for value in augmented[column]]
        for row in range(n):
            if row == column:
                continue
            factor = augmented[row][column]
            augmented[row] = [left - factor * right for left, right in zip(augmented[row], augmented[column])]
    return [augmented[index][-1] for index in range(n)]


def _ridge_fit(rows: list[list[float]], values: list[float], alpha: float = 1.0) -> list[float]:
    if not rows:
        return []
    width = len(rows[0])
    matrix = [[0.0 for _ in range(width)] for _ in range(width)]
    vector = [0.0 for _ in range(width)]
    for row, value in zip(rows, values):
        for left in range(width):
            vector[left] += row[left] * value
            for right in range(width):
                matrix[left][right] += row[left] * row[right]
    for index in range(1, width):
        matrix[index][index] += alpha
    return _solve(matrix, vector)


def _predict(coefficients: list[float], row: list[float]) -> float:
    return sum(coefficient * value for coefficient, value in zip(coefficients, row))


def run_personal_analysis(session: Session, settings: Settings, outcome_key: str, end_date: date | None = None) -> AnalysisRun:
    end_date = end_date or datetime.now(timezone.utc).date()
    start_date = end_date - timedelta(days=179)
    resolved = resolve_metrics(session, settings.user_id, start_date, end_date)
    outcome_metrics = [r for r in resolved if r['name']==outcome_key and r['is_current'] and isinstance(r['value'],(int,float))]
    outcomes: dict[date, float] = {}
    evidence_ids: dict[date, list[str]] = defaultdict(list)
    outcome_records = {}
    for target in sorted({r['date'] for r in outcome_metrics}):
        eligible = [r for r in outcome_metrics if r['date']==target]
        row = preferred_measurement(eligible,outcome_key)
        if row:
            day=date.fromisoformat(target)
            outcomes[day]=row['value'];evidence_ids[day].append(row['event_id']);outcome_records[day]=row
    from .pulse_state import effective_pulse
    sleep_by_date: dict[date, dict] = {}
    for target in sorted({r['date'] for r in resolved}):
        row=preferred_measurement([r for r in resolved if r['date']==target and r['unit']=='hours'],'sleep_duration')
        if row: sleep_by_date[date.fromisoformat(target)]=row

    factor_names = ["sleep_deficit", "energy_depletion", "stress"]
    samples: list[tuple[date, list[float], float]] = []
    for target, outcome in sorted(outcomes.items()):
        outcome_record = outcome_records[target]
        # Only ratings observed before the outcome are eligible. The old job's
        # "prework" label is neither necessary nor proof of temporal order.
        outcome_at = ensure_aware(datetime.fromisoformat(outcome_record['observed_at']))
        pulse = effective_pulse(session, settings.user_id, target, before=outcome_at)
        sleep_record = sleep_by_date.get(target)
        sleep = sleep_record['value'] if sleep_record else None
        if pulse is None or pulse.energy is None or pulse.stress is None or sleep is None:
            continue
        outcome_record = outcome_records[target]
        if (ensure_aware(datetime.fromisoformat(sleep_record['observed_at'])) > ensure_aware(datetime.fromisoformat(outcome_record['observed_at']))
            or ensure_aware(pulse.occurred_at_utc) > outcome_at):
            continue
        samples.append((target, [1.0, max(0.0, 8.0 - sleep) / 8.0, (10 - pulse.energy) / 10, pulse.stress / 10], outcome))
        evidence_ids[target].append(sleep_record['event_id'])

    eligible_days = len(samples)
    coverage = eligible_days / max(1, len(outcomes))
    payload_hash = canonical_hash({"outcome": outcome_key, "samples": samples, "model": MODEL_VERSION})
    existing = session.scalar(select(AnalysisRun).where(AnalysisRun.input_hash == payload_hash))
    if existing:
        return existing

    status = "insufficient_data"
    validation: dict[str, Any] = {"percentages_unlocked": False, "reason": "requires_56_eligible_days"}
    training_days = max(0, eligible_days - 14)
    holdout_days = min(14, max(0, eligible_days - training_days))
    attributions: list[dict[str, Any]] = []
    if eligible_days >= 56 and coverage >= 0.70:
        train = samples[:-14]
        holdout = samples[-14:]
        coefficients = _ridge_fit([item[1] for item in train], [item[2] for item in train])
        predictions = [_predict(coefficients, item[1]) for item in holdout]
        mae = sum(abs(predicted - item[2]) for predicted, item in zip(predictions, holdout)) / len(holdout)
        baseline_value = median(item[2] for item in train)
        baseline_mae = sum(abs(baseline_value - item[2]) for item in holdout) / len(holdout)
        lift = 0.0 if baseline_mae == 0 else max(0.0, (baseline_mae - mae) / baseline_mae)

        seed = int(payload_hash[:16], 16)
        rng = random.Random(seed)
        signs: list[list[int]] = [[] for _ in factor_names]
        boot_coefficients: list[list[float]] = []
        for _ in range(100):
            resample = [train[rng.randrange(len(train))] for _ in train]
            fitted = _ridge_fit([item[1] for item in resample], [item[2] for item in resample])
            boot_coefficients.append(fitted)
            for index in range(len(factor_names)):
                signs[index].append(1 if fitted[index + 1] >= 0 else -1)
        stability = [max(values.count(1), values.count(-1)) / len(values) for values in signs]
        direction_stable = all(value >= 0.70 for value in stability)
        # Regime-aware holdout and collinearity gates remain mandatory; preliminary fits cannot unlock attribution.
        unlocked = False
        preliminary_pass = lift >= 0.10 and direction_stable
        status = "calibrated" if unlocked else "validation_failed"
        validation = {
            "percentages_unlocked": unlocked,
            "complete_calibration_gates": False,
            "preliminary_validation_pass": preliminary_pass,
            "holdout_mae": round(mae, 4),
            "baseline_mae": round(baseline_mae, 4),
            "predictive_lift": round(lift, 4),
            "sign_stability": dict(zip(factor_names, [round(value, 3) for value in stability])),
            "reason": "regime_and_collinearity_validation_required",
        }
        latest = samples[-1][1]
        raw = [coefficients[index + 1] * latest[index + 1] for index in range(len(factor_names))]
        denominator = sum(abs(value) for value in raw) or 1.0
        for index, factor_name in enumerate(factor_names):
            share = abs(raw[index]) / denominator * 100 if unlocked else None
            stage, cap = evidence_stage(eligible_days)
            confidence = min(cap / 100, coverage, stability[index], max(lift, 0.01))
            factor_center=median(sample[1][index+1] for sample in samples)
            outcome_center=median(sample[2] for sample in samples)
            counter_days=[sample[0] for sample in samples if sample[1][index+1]>factor_center and
                ((coefficients[index+1]>=0 and sample[2]<outcome_center) or
                 (coefficients[index+1]<0 and sample[2]>outcome_center))]
            attributions.append(
                {
                    "factor_key": factor_name,
                    "direction": "supports_lower_output" if raw[index] < 0 else "supports_higher_output",
                    "share": share,
                    "confidence": confidence,
                    "status": stage,
                    "counterevidence":list(dict.fromkeys(identity for day in counter_days for identity in evidence_ids[day]))[:120],
                }
            )

    run = AnalysisRun(
        user_id=settings.user_id,
        outcome_key=outcome_key,
        model_version=MODEL_VERSION,
        scoring_version=SCORING_VERSION,
        period_start=start_date,
        period_end=end_date,
        eligible_days=eligible_days,
        training_days=training_days,
        holdout_days=holdout_days,
        coverage=Decimal(str(round(coverage, 4))),
        validation=validation,
        status=status,
        input_hash=payload_hash,
    )
    session.add(run)
    session.flush()
    for item in attributions:
        share = item["share"]
        session.add(
            FactorAttribution(
                analysis_id=run.analysis_id,
                factor_key=item["factor_key"],
                direction=item["direction"],
                contribution_low=None,
                contribution_high=None,
                confidence=Decimal(str(round(item["confidence"], 4))),
                matched_days=eligible_days,
                coverage=Decimal(str(round(coverage, 4))),
                evidence_event_ids=list(dict.fromkeys(identity for day,_,_ in samples for identity in evidence_ids[day]))[:120],
                counterevidence_event_ids=item.get('counterevidence',[]),
                status=item["status"],
            )
        )
    session.flush()
    return run


def serialize_analysis(session: Session, run: AnalysisRun) -> dict[str, Any]:
    rows = list(session.scalars(select(FactorAttribution).where(FactorAttribution.analysis_id == run.analysis_id)))
    return {
        "analysis_id": run.analysis_id,
        "outcome_key": run.outcome_key,
        "model_version": run.model_version,
        "status": run.status,
        "eligible_days": run.eligible_days,
        "training_days": run.training_days,
        "holdout_days": run.holdout_days,
        "coverage": float(run.coverage),
        "validation": run.validation,
        "attributions": [
            {
                "id": row.attribution_id,
                "factor_key": row.factor_key,
                "direction": row.direction,
                "contribution_low": float(row.contribution_low) if row.contribution_low is not None else None,
                "contribution_high": float(row.contribution_high) if row.contribution_high is not None else None,
                "confidence": float(row.confidence),
                "matched_days": row.matched_days,
                "coverage": float(row.coverage),
                "status": row.status,
                "evidence_event_ids": row.evidence_event_ids,
                "counterevidence_event_ids": row.counterevidence_event_ids,
            }
            for row in rows
        ],
    }
