from __future__ import annotations

import gzip
import json
import re
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import ConnectionStatus, Event, Metric, Profile, utc_now
from ..operational_time import active_timezone, policy_date_for
from ..schemas import EventCreate, PrivacyClass
from ..settings import Settings
from .event_store import create_event, queue_projection


PROTOCOL_VERSIONS = [1]
DEFAULT_PULS_USER_ID = "5ea4d000-0000-4000-8000-000000000001"
MAX_COMPRESSED_BYTES = 16 << 20
MAX_DECOMPRESSED_BYTES = 32 << 20
COUNT_FIELDS = (
    "sampleCount",
    "deletionCount",
    "routeCount",
    "seriesCount",
    "aggregateCount",
    "activitySummaryCount",
    "profileCount",
)
KINDS = {
    "quantity": None,
    "category": "category",
    "workout": "workout",
    "heartbeatSeries": "heartbeats",
    "ecg": "ecg",
    "stateOfMind": "stateOfMind",
    "medicationDose": "medicationDose",
}
AGGREGATE_ENUMS = {
    "func": {"sum", "average", "min", "max", "mostRecent", "duration"},
    "intervalUnit": {"minute", "hour", "day", "week", "month"},
    "deviceFilter": {"all", "watch", "iphone"},
}
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")


class PulsHealthBadRequest(ValueError):
    pass


class PulsHealthUnsupportedVersion(PulsHealthBadRequest):
    pass


@dataclass(frozen=True)
class CandidateMetric:
    name: str
    operational_date: date
    start: datetime
    end: datetime
    unit: str
    value_number: float | None = None
    value_text: str | None = None
    merge: str = "replace"
    sample_count: int | None = None
    provenance: dict[str, Any] = field(default_factory=dict)


AGGREGATE_METRICS: dict[tuple[str, str], tuple[str, str]] = {
    ("HKQuantityTypeIdentifierStepCount", "sum"): ("steps", "count"),
    ("HKQuantityTypeIdentifierAppleExerciseTime", "sum"): ("workout_minutes", "min"),
    ("HKQuantityTypeIdentifierAppleMoveTime", "sum"): ("move_minutes", "min"),
    ("HKQuantityTypeIdentifierAppleStandTime", "sum"): ("stand_minutes", "min"),
    ("HKQuantityTypeIdentifierActiveEnergyBurned", "sum"): ("active_energy", "kcal"),
    ("HKQuantityTypeIdentifierBasalEnergyBurned", "sum"): ("resting_energy", "kcal"),
    ("HKQuantityTypeIdentifierDistanceWalkingRunning", "sum"): ("walking_running_distance", "m"),
    ("HKQuantityTypeIdentifierDistanceCycling", "sum"): ("cycling_distance", "m"),
    ("HKQuantityTypeIdentifierDistanceSwimming", "sum"): ("swimming_distance", "m"),
    ("HKQuantityTypeIdentifierFlightsClimbed", "sum"): ("flights_climbed", "count"),
    ("HKQuantityTypeIdentifierSwimmingStrokeCount", "sum"): ("swimming_strokes", "count"),
    ("HKQuantityTypeIdentifierHeartRate", "average"): ("heart_rate_average", "count/min"),
    ("HKQuantityTypeIdentifierHeartRate", "min"): ("heart_rate_minimum", "count/min"),
    ("HKQuantityTypeIdentifierHeartRate", "max"): ("heart_rate_maximum", "count/min"),
    ("HKQuantityTypeIdentifierRestingHeartRate", "average"): ("resting_heart_rate", "count/min"),
    ("HKQuantityTypeIdentifierRestingHeartRate", "mostRecent"): ("resting_heart_rate", "count/min"),
    ("HKQuantityTypeIdentifierHeartRateVariabilitySDNN", "average"): ("hrv_sdnn", "ms"),
    ("HKQuantityTypeIdentifierHeartRateVariabilitySDNN", "mostRecent"): ("hrv_sdnn", "ms"),
    ("HKQuantityTypeIdentifierOxygenSaturation", "average"): ("oxygen_saturation_average", "%"),
    ("HKQuantityTypeIdentifierOxygenSaturation", "min"): ("oxygen_saturation_minimum", "%"),
    ("HKQuantityTypeIdentifierOxygenSaturation", "max"): ("oxygen_saturation_maximum", "%"),
    ("HKQuantityTypeIdentifierRespiratoryRate", "average"): ("respiratory_rate_average", "count/min"),
    ("HKQuantityTypeIdentifierRespiratoryRate", "min"): ("respiratory_rate_minimum", "count/min"),
    ("HKQuantityTypeIdentifierRespiratoryRate", "max"): ("respiratory_rate_maximum", "count/min"),
    ("HKQuantityTypeIdentifierVO2Max", "average"): ("vo2_max", "ml/kg*min"),
    ("HKQuantityTypeIdentifierVO2Max", "mostRecent"): ("vo2_max", "ml/kg*min"),
    ("HKQuantityTypeIdentifierWalkingHeartRateAverage", "average"): ("walking_heart_rate_average", "count/min"),
    ("HKQuantityTypeIdentifierWalkingHeartRateAverage", "mostRecent"): ("walking_heart_rate_average", "count/min"),
    ("HKQuantityTypeIdentifierBodyMass", "average"): ("body_weight", "kg"),
    ("HKQuantityTypeIdentifierBodyMass", "mostRecent"): ("body_weight", "kg"),
    ("HKQuantityTypeIdentifierBodyMassIndex", "average"): ("bmi", "count"),
    ("HKQuantityTypeIdentifierBodyMassIndex", "mostRecent"): ("bmi", "count"),
    ("HKQuantityTypeIdentifierBodyFatPercentage", "average"): ("body_fat_percentage", "%"),
    ("HKQuantityTypeIdentifierBodyFatPercentage", "mostRecent"): ("body_fat_percentage", "%"),
    ("HKQuantityTypeIdentifierLeanBodyMass", "average"): ("lean_body_mass", "kg"),
    ("HKQuantityTypeIdentifierLeanBodyMass", "mostRecent"): ("lean_body_mass", "kg"),
    ("HKQuantityTypeIdentifierAppleSleepingWristTemperature", "average"): ("sleeping_wrist_temperature", "degC"),
    ("HKQuantityTypeIdentifierAppleSleepingWristTemperature", "mostRecent"): ("sleeping_wrist_temperature", "degC"),
}


RAW_QUANTITY_ROLLUPS: dict[str, tuple[str, str, str]] = {
    "HKQuantityTypeIdentifierStepCount": ("steps", "sum", "count"),
    "HKQuantityTypeIdentifierAppleExerciseTime": ("workout_minutes", "sum", "min"),
    "HKQuantityTypeIdentifierAppleMoveTime": ("move_minutes", "sum", "min"),
    "HKQuantityTypeIdentifierAppleStandTime": ("stand_minutes", "sum", "min"),
    "HKQuantityTypeIdentifierActiveEnergyBurned": ("active_energy", "sum", "kcal"),
    "HKQuantityTypeIdentifierBasalEnergyBurned": ("resting_energy", "sum", "kcal"),
    "HKQuantityTypeIdentifierDistanceWalkingRunning": ("walking_running_distance", "sum", "m"),
    "HKQuantityTypeIdentifierDistanceCycling": ("cycling_distance", "sum", "m"),
    "HKQuantityTypeIdentifierDistanceSwimming": ("swimming_distance", "sum", "m"),
    "HKQuantityTypeIdentifierFlightsClimbed": ("flights_climbed", "sum", "count"),
    "HKQuantityTypeIdentifierSwimmingStrokeCount": ("swimming_strokes", "sum", "count"),
    "HKQuantityTypeIdentifierHeartRate": ("heart_rate", "stats", "count/min"),
    "HKQuantityTypeIdentifierRestingHeartRate": ("resting_heart_rate", "latest", "count/min"),
    "HKQuantityTypeIdentifierHeartRateVariabilitySDNN": ("hrv_sdnn", "average", "ms"),
    "HKQuantityTypeIdentifierOxygenSaturation": ("oxygen_saturation", "stats", "%"),
    "HKQuantityTypeIdentifierRespiratoryRate": ("respiratory_rate", "stats", "count/min"),
    "HKQuantityTypeIdentifierVO2Max": ("vo2_max", "latest", "ml/kg*min"),
    "HKQuantityTypeIdentifierWalkingHeartRateAverage": ("walking_heart_rate_average", "average", "count/min"),
    "HKQuantityTypeIdentifierBodyMass": ("body_weight", "latest", "kg"),
    "HKQuantityTypeIdentifierBodyMassIndex": ("bmi", "latest", "count"),
    "HKQuantityTypeIdentifierBodyFatPercentage": ("body_fat_percentage", "latest", "%"),
    "HKQuantityTypeIdentifierLeanBodyMass": ("lean_body_mass", "latest", "kg"),
    "HKQuantityTypeIdentifierAppleSleepingWristTemperature": ("sleeping_wrist_temperature", "average", "degC"),
}


ACTIVITY_SUMMARY_METRICS = {
    "moveKcal": ("activity_move", "kcal"),
    "moveGoalKcal": ("activity_move_goal", "kcal"),
    "exerciseMin": ("activity_exercise", "min"),
    "exerciseGoalMin": ("activity_exercise_goal", "min"),
    "standHours": ("activity_stand", "hours"),
    "standGoalHours": ("activity_stand_goal", "hours"),
    "moveTimeMin": ("activity_move_time", "min"),
    "moveTimeGoalMin": ("activity_move_time_goal", "min"),
}


PERCENT_FRACTION_TYPES = {
    "HKQuantityTypeIdentifierOxygenSaturation",
    "HKQuantityTypeIdentifierBodyFatPercentage",
}


SLEEP_CATEGORY_NAMES = {
    0: "in_bed",
    1: "asleep_unspecified",
    2: "awake",
    3: "asleep_core",
    4: "asleep_deep",
    5: "asleep_rem",
}
ASLEEP_CATEGORY_VALUES = {1, 3, 4, 5}


def _is_uuid(value: Any) -> bool:
    return isinstance(value, str) and UUID_RE.fullmatch(value) is not None


def _is_ms(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and value != 0
        and -62135596800000 <= value <= 253402300799999
    )


def _to_datetime(value: int | float) -> datetime:
    return datetime.fromtimestamp(float(value) / 1000, timezone.utc)


def _human_quantity_value(type_identifier: str, value: int | float) -> float:
    normalized = float(value)
    if type_identifier in PERCENT_FRACTION_TYPES and abs(normalized) <= 1.5:
        return normalized * 100
    return normalized


def _generic_metric_name(type_identifier: str) -> str:
    stem = type_identifier.removeprefix("HKQuantityTypeIdentifier")
    snake = re.sub(r"(?<!^)(?=[A-Z])", "_", stem).lower()
    snake = re.sub(r"[^a-z0-9]+", "_", snake).strip("_")
    return f"health_{snake[:100] or 'quantity'}"


def decode_pulshealth_batch(
    body: bytes,
    *,
    content_encoding: str | None,
    protocol_header: str | None,
) -> dict[str, Any]:
    if len(body) > MAX_COMPRESSED_BYTES:
        raise PulsHealthBadRequest("compressed body is too large")
    protocol = (protocol_header or "").strip()
    if protocol and (not protocol.isdigit() or int(protocol) not in PROTOCOL_VERSIONS):
        raise PulsHealthUnsupportedVersion("unsupported protocol version")

    encoding = (content_encoding or "identity").strip().lower()
    if encoding == "gzip":
        try:
            body = gzip.decompress(body)
        except (OSError, EOFError) as exc:
            raise PulsHealthBadRequest("invalid gzip body") from exc
    elif encoding not in {"", "identity"}:
        raise PulsHealthBadRequest(f"unsupported Content-Encoding: {encoding}")
    if len(body) > MAX_DECOMPRESSED_BYTES:
        raise PulsHealthBadRequest("decompressed body is too large")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PulsHealthBadRequest("body is not valid UTF-8") from exc

    raw_lines = [line for line in text.splitlines() if line.strip()]
    if not raw_lines:
        raise PulsHealthBadRequest("empty body: missing batch header")
    try:
        objects = [json.loads(line) for line in raw_lines]
    except json.JSONDecodeError as exc:
        raise PulsHealthBadRequest("invalid NDJSON") from exc
    if not all(isinstance(item, dict) for item in objects):
        raise PulsHealthBadRequest("every NDJSON line must be an object")

    header = objects[0]
    version = header.get("schemaVersion")
    if version is not None and version not in PROTOCOL_VERSIONS:
        raise PulsHealthUnsupportedVersion("unsupported protocol version")
    if protocol and version not in (None, int(protocol)):
        raise PulsHealthUnsupportedVersion("protocol header disagrees with batch")
    if not _is_uuid(header.get("batchID")):
        raise PulsHealthBadRequest("batchID must be a UUID")
    if not isinstance(header.get("deviceID"), str) or not header["deviceID"].strip():
        raise PulsHealthBadRequest("deviceID is required")
    if not isinstance(header.get("type"), str) or not header["type"].strip():
        raise PulsHealthBadRequest("type is required")
    if header.get("reason") not in {"backfill", "incremental", "manual", "reconciliation"}:
        raise PulsHealthBadRequest("invalid batch reason")
    if not _is_ms(header.get("exportedAt")):
        raise PulsHealthBadRequest("exportedAt must be epoch milliseconds")

    counts = {name: header.get(name, 0) for name in COUNT_FIELDS}
    if any(
        isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > 100_000
        for value in counts.values()
    ):
        raise PulsHealthBadRequest("invalid batch counts")
    if counts["profileCount"] > 1 or sum(counts.values()) > 200_000:
        raise PulsHealthBadRequest("too many declared lines")
    if len(objects) != 1 + sum(counts.values()):
        raise PulsHealthBadRequest("body line count does not match batch header")

    batch: dict[str, Any] = {
        "header": header,
        "samples": [],
        "deletions": [],
        "routes": [],
        "series": [],
        "aggregates": [],
        "activitySummaries": [],
        "profile": None,
    }
    position = 1

    def take(count_name: str, target: str, wrapper: str | None = None) -> None:
        nonlocal position
        for index in range(counts[count_name]):
            item = objects[position]
            position += 1
            if wrapper is not None:
                item = item.get(wrapper)
                if not isinstance(item, dict):
                    raise PulsHealthBadRequest(f"{target} {index + 1}: missing {wrapper}")
            batch[target].append(item)

    take("sampleCount", "samples")
    take("deletionCount", "deletions", "deleted")
    take("routeCount", "routes", "route")
    take("seriesCount", "series", "series")
    take("aggregateCount", "aggregates", "aggregate")
    take("activitySummaryCount", "activitySummaries", "activitySummary")
    if counts["profileCount"]:
        profile_line = objects[position].get("profile")
        if not isinstance(profile_line, dict):
            raise PulsHealthBadRequest("profile 1: missing profile")
        batch["profile"] = profile_line

    for index, sample in enumerate(batch["samples"], start=1):
        if (
            not _is_uuid(sample.get("uuid"))
            or not isinstance(sample.get("type"), str)
            or sample.get("kind") not in KINDS
            or not _is_ms(sample.get("start"))
        ):
            raise PulsHealthBadRequest(f"sample {index}: invalid identity or time")
        detail = KINDS[sample["kind"]]
        if detail is not None and sample.get(detail) is None:
            raise PulsHealthBadRequest(f"sample {index}: missing {detail}")

    for index, deletion in enumerate(batch["deletions"], start=1):
        if not _is_uuid(deletion.get("uuid")) or not isinstance(deletion.get("type"), str):
            raise PulsHealthBadRequest(f"deletion {index}: invalid identity")
    for target in ("routes", "series"):
        for index, line in enumerate(batch[target], start=1):
            if not _is_uuid(line.get("workoutUUID")):
                raise PulsHealthBadRequest(f"{target} {index}: invalid workout UUID")
            points = line.get("points")
            if not isinstance(points, list) or len(points) > 4000:
                raise PulsHealthBadRequest(f"{target} {index}: invalid points")
    for index, aggregate in enumerate(batch["aggregates"], start=1):
        interval = aggregate.get("intervalValue")
        if (
            not isinstance(aggregate.get("type"), str)
            or any(aggregate.get(field) not in allowed for field, allowed in AGGREGATE_ENUMS.items())
            or isinstance(interval, bool)
            or not isinstance(interval, int)
            or interval < 1
            or not _is_ms(aggregate.get("bucketStart"))
            or not _is_ms(aggregate.get("bucketEnd"))
            or aggregate["bucketEnd"] <= aggregate["bucketStart"]
        ):
            raise PulsHealthBadRequest(f"aggregate {index}: invalid aggregate")
    return batch


def _merge_intervals(intervals: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    merged: list[list[datetime]] = []
    for start, end in sorted(intervals):
        if not merged or start > merged[-1][1]:
            merged.append([start, end])
        elif end > merged[-1][1]:
            merged[-1][1] = end
    return [(start, end) for start, end in merged]


def _sleep_sessions(
    intervals: list[tuple[datetime, datetime]],
) -> list[list[tuple[datetime, datetime]]]:
    sessions: list[list[tuple[datetime, datetime]]] = []
    for interval in _merge_intervals(intervals):
        if not sessions or interval[0] - sessions[-1][-1][1] > timedelta(hours=4):
            sessions.append([interval])
        else:
            sessions[-1].append(interval)
    return sessions


def _reported_timezone(line: dict[str, Any], fallback: str) -> str:
    for key in (
        "bucketEndContext",
        "endContext",
        "bucketStartContext",
        "startContext",
        "temporalContext",
    ):
        context = line.get(key)
        if isinstance(context, dict) and isinstance(context.get("timeZoneID"), str):
            return context["timeZoneID"]
    return fallback


def _candidate_metrics(
    batch: dict[str, Any], settings: Settings, operational_timezone: str
) -> tuple[list[CandidateMetric], str]:
    candidates: list[CandidateMetric] = []
    reported_timezone = operational_timezone
    authoritative_keys: set[tuple[str, date]] = set()
    for aggregate in batch["aggregates"]:
        mapping = AGGREGATE_METRICS.get((aggregate.get("type"), aggregate.get("func")))
        if (
            mapping is None
            or aggregate.get("intervalValue") != 1
            or aggregate.get("intervalUnit") != "day"
            or aggregate.get("deviceFilter") != "all"
            or not isinstance(aggregate.get("value"), (int, float))
            or isinstance(aggregate.get("value"), bool)
        ):
            continue
        start = _to_datetime(aggregate["bucketStart"])
        end = _to_datetime(aggregate["bucketEnd"])
        reported_timezone = _reported_timezone(aggregate, reported_timezone)
        metric_date = policy_date_for(
            end - timedelta(milliseconds=1), operational_timezone, settings
        )
        unit = aggregate.get("unit") if isinstance(aggregate.get("unit"), str) else mapping[1]
        unit = unit[:64] or mapping[1]
        authoritative_keys.add((mapping[0], metric_date))
        candidates.append(
            CandidateMetric(
                name=mapping[0],
                operational_date=metric_date,
                start=start,
                end=end,
                unit=unit,
                value_number=_human_quantity_value(aggregate["type"], aggregate["value"]),
            )
        )

    raw_groups: dict[tuple[str, date], list[dict[str, Any]]] = {}
    for sample in batch["samples"]:
        type_identifier = sample.get("type")
        if (
            sample.get("kind") != "quantity"
            or not isinstance(type_identifier, str)
            or not isinstance(sample.get("value"), (int, float))
            or isinstance(sample.get("value"), bool)
        ):
            continue
        known_rollup = type_identifier in RAW_QUANTITY_ROLLUPS
        mi_source = any(
            marker in str(sample.get("sourceName", "")).lower()
            for marker in ("mi fitness", "xiaomi", "zepp life")
        )
        if not known_rollup and not mi_source:
            continue
        end = _to_datetime(sample.get("end") or sample["start"])
        metric_date = policy_date_for(
            end, operational_timezone, settings
        )
        raw_groups.setdefault((type_identifier, metric_date), []).append(sample)

    for (type_identifier, metric_date), raw_samples in raw_groups.items():
        preferred = [
            item
            for item in raw_samples
            if any(
                marker in str(item.get("sourceName", "")).lower()
                for marker in ("mi fitness", "xiaomi", "zepp life")
            )
        ]
        samples = preferred or raw_samples
        configured_rollup = RAW_QUANTITY_ROLLUPS.get(type_identifier)
        if configured_rollup is None:
            base_name, mode, default_unit = _generic_metric_name(type_identifier), "generic", "count"
        else:
            base_name, mode, default_unit = configured_rollup
        values = [_human_quantity_value(type_identifier, item["value"]) for item in samples]
        starts = [_to_datetime(item["start"]) for item in samples]
        ends = [_to_datetime(item.get("end") or item["start"]) for item in samples]
        unit = next(
            (str(item["unit"])[:64] for item in samples if isinstance(item.get("unit"), str) and item["unit"]),
            default_unit,
        )
        for item in samples:
            reported_timezone = _reported_timezone(item, reported_timezone)

        raw_candidates: list[CandidateMetric] = []
        if mode == "sum":
            raw_candidates.append(
                CandidateMetric(
                    name=base_name,
                    operational_date=metric_date,
                    start=min(starts),
                    end=max(ends),
                    unit=unit,
                    value_number=sum(values),
                    merge="additive",
                    sample_count=len(values),
                )
            )
        elif mode in {"average", "stats", "generic"}:
            raw_candidates.append(
                CandidateMetric(
                    name=f"{base_name}_average" if mode in {"stats", "generic"} else base_name,
                    operational_date=metric_date,
                    start=min(starts),
                    end=max(ends),
                    unit=unit,
                    value_number=sum(values) / len(values),
                    merge="weighted_average",
                    sample_count=len(values),
                )
            )
            if mode in {"stats", "generic"}:
                raw_candidates.extend(
                    [
                        CandidateMetric(
                            name=f"{base_name}_minimum",
                            operational_date=metric_date,
                            start=min(starts),
                            end=max(ends),
                            unit=unit,
                            value_number=min(values),
                            merge="minimum",
                        ),
                        CandidateMetric(
                            name=f"{base_name}_maximum",
                            operational_date=metric_date,
                            start=min(starts),
                            end=max(ends),
                            unit=unit,
                            value_number=max(values),
                            merge="maximum",
                        ),
                    ]
                )
            if mode == "generic":
                latest_index = max(range(len(samples)), key=lambda index: ends[index])
                raw_candidates.append(
                    CandidateMetric(
                        name=f"{base_name}_latest",
                        operational_date=metric_date,
                        start=starts[latest_index],
                        end=ends[latest_index],
                        unit=unit,
                        value_number=values[latest_index],
                        merge="latest_number",
                    )
                )
        elif mode == "latest":
            latest_index = max(range(len(samples)), key=lambda index: ends[index])
            raw_candidates.append(
                CandidateMetric(
                    name=base_name,
                    operational_date=metric_date,
                    start=starts[latest_index],
                    end=ends[latest_index],
                    unit=unit,
                    value_number=values[latest_index],
                    merge="latest_number",
                )
            )
        candidates.extend(
            item for item in raw_candidates if (item.name, item.operational_date) not in authoritative_keys
        )

    sleep_intervals: list[tuple[datetime, datetime]] = []
    in_bed_intervals: list[tuple[datetime, datetime]] = []
    for sample in batch["samples"]:
        if (
            sample.get("type") != "HKCategoryTypeIdentifierSleepAnalysis"
            or sample.get("kind") != "category"
        ):
            continue
        start = _to_datetime(sample["start"])
        end = _to_datetime(sample.get("end") or sample["start"])
        if end <= start:
            continue
        reported_timezone = _reported_timezone(sample, reported_timezone)
        if sample.get("category") in ASLEEP_CATEGORY_VALUES:
            sleep_intervals.append((start, end))
        elif sample.get("category") == 0:
            in_bed_intervals.append((start, end))

    sessions = _sleep_sessions(sleep_intervals)

    for intervals in sessions:
        start = intervals[0][0]
        end = intervals[-1][1]
        metric_date = policy_date_for(end, operational_timezone, settings)
        hours = sum((interval_end - interval_start).total_seconds() for interval_start, interval_end in intervals) / 3600
        candidates.extend(
            [
                CandidateMetric(
                    name="sleep_duration",
                    operational_date=metric_date,
                    start=start,
                    end=end,
                    unit="hours",
                    value_number=round(hours, 4),
                    merge="maximum",
                ),
                CandidateMetric(
                    name="sleep_start",
                    operational_date=metric_date,
                    start=start,
                    end=end,
                    unit="iso8601",
                    value_text=start.isoformat(),
                    merge="earliest",
                ),
                CandidateMetric(
                    name="sleep_end",
                    operational_date=metric_date,
                    start=start,
                    end=end,
                    unit="iso8601",
                    value_text=end.isoformat(),
                    merge="latest",
                ),
            ]
        )

    for intervals in _sleep_sessions(in_bed_intervals):
        start = intervals[0][0]
        end = intervals[-1][1]
        metric_date = policy_date_for(end, operational_timezone, settings)
        hours = sum((interval_end - interval_start).total_seconds() for interval_start, interval_end in intervals) / 3600
        candidates.extend(
            [
                CandidateMetric(
                    name="time_in_bed",
                    operational_date=metric_date,
                    start=start,
                    end=end,
                    unit="hours",
                    value_number=round(hours, 4),
                    merge="maximum",
                ),
                CandidateMetric(
                    name="in_bed_start",
                    operational_date=metric_date,
                    start=start,
                    end=end,
                    unit="iso8601",
                    value_text=start.isoformat(),
                    merge="earliest",
                ),
                CandidateMetric(
                    name="in_bed_end",
                    operational_date=metric_date,
                    start=start,
                    end=end,
                    unit="iso8601",
                    value_text=end.isoformat(),
                    merge="latest",
                ),
            ]
        )

    sleep_stages = {
        1: "sleep_unspecified",
        2: "sleep_awake",
        3: "sleep_core",
        4: "sleep_deep",
        5: "sleep_rem",
    }
    stage_intervals: dict[tuple[date, str], list[tuple[datetime, datetime]]] = {}
    for sample in batch["samples"]:
        stage_name = sleep_stages.get(sample.get("category"))
        if sample.get("type") != "HKCategoryTypeIdentifierSleepAnalysis" or stage_name is None:
            continue
        start = _to_datetime(sample["start"])
        end = _to_datetime(sample.get("end") or sample["start"])
        if end <= start:
            continue
        session_end = next(
            (
                intervals[-1][1]
                for intervals in sessions
                if start >= intervals[0][0] and end <= intervals[-1][1]
            ),
            end,
        )
        metric_date = policy_date_for(
            session_end, operational_timezone, settings
        )
        stage_intervals.setdefault((metric_date, stage_name), []).append((start, end))
    for (metric_date, stage_name), intervals in stage_intervals.items():
        merged = _merge_intervals(intervals)
        duration = sum((end - start).total_seconds() for start, end in merged) / 3600
        candidates.append(
            CandidateMetric(
                name=stage_name,
                operational_date=metric_date,
                start=min(start for start, _ in merged),
                end=max(end for _, end in merged),
                unit="hours",
                value_number=round(duration, 4),
                merge="maximum",
            )
        )

    for summary in batch["activitySummaries"]:
        if not _is_ms(summary.get("date")):
            continue
        start = _to_datetime(summary["date"])
        end = start + timedelta(days=1)
        local_date = summary.get("localDate")
        try:
            metric_date = date.fromisoformat(local_date) if isinstance(local_date, str) else policy_date_for(
                start, operational_timezone, settings
            )
        except ValueError:
            continue
        reported_timezone = _reported_timezone(summary, reported_timezone)
        for field, (name, unit) in ACTIVITY_SUMMARY_METRICS.items():
            value = summary.get(field)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                candidates.append(
                    CandidateMetric(
                        name=name,
                        operational_date=metric_date,
                        start=start,
                        end=end,
                        unit=unit,
                        value_number=float(value),
                    )
                )

    workouts_by_date: dict[date, list[dict[str, Any]]] = {}
    for sample in batch["samples"]:
        if sample.get("kind") != "workout" or not isinstance(sample.get("workout"), dict):
            continue
        end = _to_datetime(sample.get("end") or sample["start"])
        metric_date = policy_date_for(end, operational_timezone, settings)
        workouts_by_date.setdefault(metric_date, []).append(sample)
    for metric_date, workouts in workouts_by_date.items():
        starts = [_to_datetime(item["start"]) for item in workouts]
        ends = [_to_datetime(item.get("end") or item["start"]) for item in workouts]
        summaries = [item["workout"] for item in workouts]
        values = {
            "workout_sessions": (float(len(workouts)), "count"),
            "workout_duration": (
                sum(float(item.get("duration", 0)) for item in summaries) / 60,
                "min",
            ),
            "workout_energy": (
                sum(float(item.get("totalEnergyKcal", 0) or 0) for item in summaries),
                "kcal",
            ),
            "workout_distance": (
                sum(float(item.get("totalDistanceMeters", 0) or 0) for item in summaries),
                "m",
            ),
        }
        for name, (value, unit) in values.items():
            candidates.append(
                CandidateMetric(
                    name=name,
                    operational_date=metric_date,
                    start=min(starts),
                    end=max(ends),
                    unit=unit,
                    value_number=value,
                    merge="additive",
                    sample_count=len(workouts),
                )
            )
        activity_counts: dict[str, int] = {}
        for item in summaries:
            activity = re.sub(r"[^a-z0-9]+", "_", str(item.get("activityType", "other")).lower()).strip("_")
            activity = activity[:48] or "other"
            activity_counts[activity] = activity_counts.get(activity, 0) + 1
        for activity, count in activity_counts.items():
            candidates.append(
                CandidateMetric(
                    name=f"workout_{activity}_sessions",
                    operational_date=metric_date,
                    start=min(starts),
                    end=max(ends),
                    unit="count",
                    value_number=float(count),
                    merge="additive",
                    sample_count=count,
                )
            )
    return candidates, reported_timezone


def _metric_hash(candidate: CandidateMetric) -> str:
    content = {
        "name": candidate.name,
        "number": candidate.value_number,
        "text": candidate.value_text,
        "unit": candidate.unit,
        "start": candidate.start.isoformat(),
        "end": candidate.end.isoformat(),
        "source": "pulshealth",
    }
    return sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _upsert_current_metric(session: Session, event: Event, candidate: CandidateMetric, *, source: str = 'pulshealth') -> None:
    if candidate.provenance:
        fingerprint = sha256((_metric_hash(candidate) + json.dumps(candidate.provenance, sort_keys=True)).encode()).hexdigest()
        if source=='apple_health':
            # A later approved device snapshot may return to an earlier value.
            # Preserve that revision rather than colliding with its old hash.
            fingerprint=sha256((fingerprint+event.event_id).encode()).hexdigest()
        exists = session.scalar(select(Metric.metric_id).join(Event, Event.event_id == Metric.event_id).where(
            Event.user_id == event.user_id, Metric.payload_hash == fingerprint))
        if not exists:
            session.add(Metric(event_id=event.event_id, metric_name=candidate.name,
                value_number=Decimal(str(candidate.value_number)) if candidate.value_number is not None else None,
                value_text=candidate.value_text, unit=candidate.unit, source=source,
                time_start_utc=candidate.start, time_end_utc=candidate.end,
                operational_date=candidate.operational_date, confidence=Decimal('1'),
                payload_hash=fingerprint, provenance=candidate.provenance))
        return
    existing = session.scalar(
        select(Metric).join(Event, Event.event_id == Metric.event_id)
        .where(
            Event.user_id == event.user_id,
            Metric.metric_name == candidate.name,
            Metric.source == source,
            Metric.operational_date == candidate.operational_date,
        )
        .order_by(Metric.created_at.desc())
        .limit(1)
    )
    value_number = candidate.value_number
    value_text = candidate.value_text
    start, end = candidate.start, candidate.end
    if existing is not None:
        existing_start = existing.time_start_utc
        existing_end = existing.time_end_utc
        if existing_start.tzinfo is None:
            existing_start = existing_start.replace(tzinfo=timezone.utc)
        if existing_end.tzinfo is None:
            existing_end = existing_end.replace(tzinfo=timezone.utc)
        if candidate.merge == "maximum" and existing.value_number is not None and value_number is not None:
            if float(existing.value_number) > value_number:
                value_number = float(existing.value_number)
                start, end = existing.time_start_utc, existing.time_end_utc
        elif candidate.merge == "minimum" and existing.value_number is not None and value_number is not None:
            if float(existing.value_number) < value_number:
                value_number = float(existing.value_number)
            start, end = min(start, existing_start), max(end, existing_end)
        elif candidate.merge == "additive" and existing.value_number is not None and value_number is not None:
            value_number += float(existing.value_number)
            start, end = min(start, existing_start), max(end, existing_end)
            if candidate.sample_count is not None:
                previous_count = 0
                if existing.value_text and re.fullmatch(r"samples:\d+", existing.value_text):
                    previous_count = int(existing.value_text.split(":", 1)[1])
                value_text = f"samples:{previous_count + candidate.sample_count}"
        elif candidate.merge == "weighted_average" and existing.value_number is not None and value_number is not None:
            previous_count = 1
            if existing.value_text and re.fullmatch(r"samples:\d+", existing.value_text):
                previous_count = int(existing.value_text.split(":", 1)[1])
            proposed_count = candidate.sample_count or 1
            combined_count = previous_count + proposed_count
            value_number = (
                float(existing.value_number) * previous_count + value_number * proposed_count
            ) / combined_count
            value_text = f"samples:{combined_count}"
            start, end = min(start, existing_start), max(end, existing_end)
        elif candidate.merge == "latest_number" and existing.value_number is not None:
            if existing_end > end:
                value_number = float(existing.value_number)
                value_text = existing.value_text
                start, end = existing_start, existing_end
        elif candidate.merge in {"earliest", "latest"} and existing.value_text:
            current = datetime.fromisoformat(existing.value_text.replace("Z", "+00:00"))
            proposed = datetime.fromisoformat((value_text or "").replace("Z", "+00:00"))
            chosen = min(current, proposed) if candidate.merge == "earliest" else max(current, proposed)
            value_text = chosen.isoformat()
            start = min(start, existing_start)
            end = max(end, existing_end)

    if existing is None and candidate.merge == "weighted_average" and candidate.sample_count is not None:
        value_text = f"samples:{candidate.sample_count}"
    elif existing is None and candidate.merge == "additive" and candidate.sample_count is not None:
        value_text = f"samples:{candidate.sample_count}"

    final = CandidateMetric(
        name=candidate.name,
        operational_date=candidate.operational_date,
        start=start,
        end=end,
        unit=candidate.unit,
        value_number=value_number,
        value_text=value_text,
        merge=candidate.merge,
    )
    if existing is None:
        session.add(
            Metric(
                event_id=event.event_id,
                metric_name=final.name,
                value_number=Decimal(str(final.value_number)) if final.value_number is not None else None,
                value_text=final.value_text,
                unit=final.unit,
                source=source,
                time_start_utc=final.start,
                time_end_utc=final.end,
                operational_date=final.operational_date,
                confidence=Decimal("1"),
                payload_hash=_metric_hash(final),
            )
        )
        return
    existing.event_id = event.event_id
    existing.value_number = Decimal(str(final.value_number)) if final.value_number is not None else None
    existing.value_text = final.value_text
    existing.unit = final.unit
    existing.time_start_utc = final.start
    existing.time_end_utc = final.end
    existing.payload_hash = _metric_hash(final)


def ingest_pulshealth_batch(
    session: Session,
    batch: dict[str, Any],
    settings: Settings,
    user_id: str,
) -> dict[str, int]:
    header = batch["header"]
    batch_id = str(uuid.UUID(header["batchID"]))
    exported_at = _to_datetime(header["exportedAt"])
    sleep_category_counts = Counter(
        SLEEP_CATEGORY_NAMES.get(item.get("category"), f"unknown_{item.get('category')}")
        for item in batch["samples"]
        if item.get("type") == "HKCategoryTypeIdentifierSleepAnalysis"
        and item.get("kind") == "category"
    )
    health_types = {
        str(item.get("type"))
        for target in ("samples", "deletions", "aggregates")
        for item in batch[target]
        if isinstance(item.get("type"), str)
    }
    if isinstance(header.get("type"), str):
        health_types.add(header["type"])
    profile = session.get(Profile, settings.user_id)
    operational_timezone = active_timezone(
        profile.operational_timezone if profile else settings.operational_timezone,
        profile.travel_timezone if profile else None,
        profile.travel_until if profile else None,
        exported_at,
    )
    marker, created = create_event(
        session,
        EventCreate(
            source="pulshealth_batch",
            source_event_id=batch_id,
            event_type="health.sync_batch",
            occurred_at_utc=exported_at,
            source_timezone=operational_timezone,
            operational_timezone=operational_timezone,
            privacy_class=PrivacyClass.AGGREGATE_ONLY,
            payload={
                "batch_id": batch_id,
                "source_kind": "device",
                "reason": header["reason"],
                "counts": {name: header.get(name, 0) for name in COUNT_FIELDS},
                "health_types": sorted(health_types),
                "sleep_category_counts": dict(sorted(sleep_category_counts.items())),
                "raw_samples_persisted": False,
            },
            confidence=1.0,
        ),
        settings,
    )
    result = {
        "accepted": 0,
        "deleted": 0,
        "duplicates": 0,
        "routePoints": 0,
        "seriesPoints": 0,
        "aggregateSamples": 0,
        "activitySummaries": 0,
    }
    if not created:
        result["duplicates"] = len(batch["samples"])
        return result

    candidates, reported_timezone = _candidate_metrics(batch, settings, operational_timezone)
    from .health_observations import record_observations, observation_candidates
    touched = record_observations(session, batch, settings,marker.event_id)
    sleep_names = {'sleep_duration', 'sleep_start', 'sleep_end', 'time_in_bed', 'in_bed_start',
                  'in_bed_end', 'sleep_unspecified', 'sleep_awake', 'sleep_core', 'sleep_deep', 'sleep_rem'}
    # Sleep is rebuilt from durable UUIDs separately for every source. Never
    # merge two devices or add in-bed time to actual asleep intervals.
    candidates = [r for r in candidates if r.name not in sleep_names]
    candidates.extend(observation_candidates(session, settings, operational_timezone, touched))
    by_date: dict[date, list[CandidateMetric]] = {}
    for candidate in candidates:
        by_date.setdefault(candidate.operational_date, []).append(candidate)
    for metric_date, day_metrics in by_date.items():
        occurred = max(item.end for item in day_metrics)
        day_event, day_created = create_event(
            session,
            EventCreate(
                source="pulshealth",
                source_event_id=f"{batch_id}:{metric_date.isoformat()}",
                event_type="health.daily_aggregates",
                occurred_at_utc=occurred,
                source_timezone=reported_timezone,
                operational_timezone=operational_timezone,
                privacy_class=PrivacyClass.AGGREGATE_ONLY,
                payload={
                    "batch_id": batch_id,
                    "source_kind": "device",
                    "metrics": [
                        {
                            "name": item.name,
                            "value": item.value_number if item.value_number is not None else item.value_text,
                            "unit": item.unit,
                            "start": item.start.isoformat(),
                            "end": item.end.isoformat(),
                        }
                        for item in day_metrics
                    ],
                    "raw_samples_persisted": False,
                },
                confidence=1.0,
            ),
            settings,
        )
        if not day_created:
            continue
        for candidate in day_metrics:
            _upsert_current_metric(session, day_event, candidate)
        from .health_observations import bind_observation_evidence
        bind_observation_evidence(session,settings,day_event,day_metrics)
        for target in ("dashboard", "sheets", "obsidian"):
            queue_projection(
                session,
                event_id=day_event.event_id,
                target=target,
                job_type="event_projection",
                payload={"event_id": day_event.event_id},
                dedupe_key=f"event:{day_event.event_id}:{target}",
            )

    connection = session.get(ConnectionStatus, "apple_health")
    if connection is None:
        connection = ConnectionStatus(integration="apple_health", status="unknown")
        session.add(connection)
    connection.status = "healthy"
    connection.last_attempt_at = utc_now()
    connection.last_success_at = utc_now()
    connection.failure_category = None
    connection.manual_intervention_required = False
    previous_details = connection.details if isinstance(connection.details, dict) else {}
    previous_metrics = {
        str(item) for item in previous_details.get("metrics_received", []) if isinstance(item, str)
    }
    previous_types = {
        str(item) for item in previous_details.get("health_types_seen", []) if isinstance(item, str)
    }
    connection.details = {
        "source": "pulshealth",
        "batch_id": batch_id,
        "device_id": header["deviceID"],
        "metrics_received": sorted(previous_metrics | {item.name for item in candidates}),
        "health_types_seen": sorted(previous_types | health_types)[:256],
        "raw_samples_persisted": False,
        "reported_timezone": reported_timezone,
        "operational_timezone": operational_timezone,
        "user_id_matches": user_id == settings.pulshealth_user_id,
    }
    connection.updated_at = utc_now()
    from .connections import record_connection
    record_connection(session, "pulshealth", status="healthy", success=True, details={"source":"apple_health","raw_samples_persisted":False})
    session.flush()

    result["accepted"] = len(batch["samples"])
    result["routePoints"] = sum(len(item.get("points", [])) for item in batch["routes"])
    result["seriesPoints"] = sum(len(item.get("points", [])) for item in batch["series"])
    result["aggregateSamples"] = len(batch["aggregates"])
    result["activitySummaries"] = len(batch["activitySummaries"])
    return result


def pulshealth_capabilities() -> dict[str, Any]:
    return {
        "protocolVersions": PROTOCOL_VERSIONS,
        "features": ["batches", "aggregates"],
        "server": "ahsan-os-core",
        "version": "2.0.0a1",
    }
