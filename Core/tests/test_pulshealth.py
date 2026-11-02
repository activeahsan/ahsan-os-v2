from __future__ import annotations

import gzip
import json
from datetime import datetime, timezone

import pytest

from ahsan_os.models import Event, Metric, ProjectionOutbox
from ahsan_os.services.pulshealth import (
    PulsHealthUnsupportedVersion,
    decode_pulshealth_batch,
    ingest_pulshealth_batch,
)


USER_ID = "5ea4d000-0000-4000-8000-000000000001"


def _batch(batch_id: str, *, steps: float = 6420, sleep_hours: int = 7) -> bytes:
    start_ms = 1790794800000  # 2026-09-30 19:00:00Z / midnight PKT
    end_ms = 1790881200000
    sleep_start_ms = 1790798400000
    sleep_split_ms = sleep_start_ms + (sleep_hours * 3600 * 1000 // 2)
    sleep_end_ms = sleep_start_ms + sleep_hours * 3600 * 1000
    lines = [
        {
            "schemaVersion": 1,
            "clientVersion": "test/1",
            "batchID": batch_id,
            "deviceID": "test-iphone",
            "type": "HKCategoryTypeIdentifierSleepAnalysis",
            "reason": "incremental",
            "exportedAt": end_ms,
            "sampleCount": 2,
            "deletionCount": 0,
            "routeCount": 0,
            "seriesCount": 0,
            "aggregateCount": 2,
            "activitySummaryCount": 0,
            "profileCount": 0,
        },
        {
            "uuid": "11111111-1111-4111-8111-111111111111",
            "type": "HKCategoryTypeIdentifierSleepAnalysis",
            "kind": "category",
            "start": sleep_start_ms,
            "end": sleep_split_ms,
            "category": 3,
            "sourceName": "Mi Fitness",
            "endContext": {"timeZoneID": "Asia/Karachi"},
        },
        {
            "uuid": "22222222-2222-4222-8222-222222222222",
            "type": "HKCategoryTypeIdentifierSleepAnalysis",
            "kind": "category",
            "start": sleep_split_ms,
            "end": sleep_end_ms,
            "category": 4,
            "sourceName": "Mi Fitness",
        },
        {
            "aggregate": {
                "type": "HKQuantityTypeIdentifierStepCount",
                "func": "sum",
                "intervalValue": 1,
                "intervalUnit": "day",
                "deviceFilter": "all",
                "bucketStart": start_ms,
                "bucketEnd": end_ms,
                "value": steps,
                "unit": "count",
                "bucketEndContext": {"timeZoneID": "Asia/Karachi"},
            }
        },
        {
            "aggregate": {
                "type": "HKQuantityTypeIdentifierAppleExerciseTime",
                "func": "sum",
                "intervalValue": 1,
                "intervalUnit": "day",
                "deviceFilter": "all",
                "bucketStart": start_ms,
                "bucketEnd": end_ms,
                "value": 31,
                "unit": "min",
            }
        },
    ]
    return ("\n".join(json.dumps(line, separators=(",", ":")) for line in lines) + "\n").encode()


def _in_bed_batch(batch_id: str) -> bytes:
    start_ms = 1790798400000
    end_ms = start_ms + 8 * 3600 * 1000
    lines = [
        {
            "schemaVersion": 1,
            "clientVersion": "test/1",
            "batchID": batch_id,
            "deviceID": "test-iphone",
            "type": "HKCategoryTypeIdentifierSleepAnalysis",
            "reason": "manual",
            "exportedAt": end_ms,
            "sampleCount": 1,
            "deletionCount": 0,
            "routeCount": 0,
            "seriesCount": 0,
            "aggregateCount": 0,
            "activitySummaryCount": 0,
            "profileCount": 0,
        },
        {
            "uuid": "80000000-0000-4000-8000-000000000001",
            "type": "HKCategoryTypeIdentifierSleepAnalysis",
            "kind": "category",
            "start": start_ms,
            "end": end_ms,
            "category": 0,
            "sourceName": "Mi Fitness",
            "endContext": {"timeZoneID": "Asia/Karachi"},
        },
    ]
    return ("\n".join(json.dumps(line, separators=(",", ":")) for line in lines) + "\n").encode()


def _rich_batch(batch_id: str) -> bytes:
    start_ms = 1790794800000
    end_ms = 1790881200000
    sample_time = start_ms + 12 * 3600 * 1000
    samples = [
        {
            "uuid": f"30000000-0000-4000-8000-00000000000{index}",
            "type": "HKQuantityTypeIdentifierHeartRate",
            "kind": "quantity",
            "start": sample_time + index * 1000,
            "end": sample_time + index * 1000 + 500,
            "value": value,
            "unit": "count/min",
            "sourceName": "Mi Fitness",
        }
        for index, value in enumerate((60, 70, 80), start=1)
    ]
    samples.extend(
        [
            {
                "uuid": "40000000-0000-4000-8000-000000000001",
                "type": "HKQuantityTypeIdentifierOxygenSaturation",
                "kind": "quantity",
                "start": sample_time,
                "end": sample_time + 500,
                "value": 0.97,
                "unit": "%",
                "sourceName": "Mi Fitness",
            },
            {
                "uuid": "40000000-0000-4000-8000-000000000002",
                "type": "HKQuantityTypeIdentifierOxygenSaturation",
                "kind": "quantity",
                "start": sample_time + 1000,
                "end": sample_time + 1500,
                "value": 0.98,
                "unit": "%",
                "sourceName": "Mi Fitness",
            },
            {
                "uuid": "50000000-0000-4000-8000-000000000001",
                "type": "HKQuantityTypeIdentifierActiveEnergyBurned",
                "kind": "quantity",
                "start": sample_time,
                "end": sample_time + 3600000,
                "value": 120,
                "unit": "kcal",
                "sourceName": "Mi Fitness",
            },
            {
                "uuid": "50000000-0000-4000-8000-000000000002",
                "type": "HKQuantityTypeIdentifierActiveEnergyBurned",
                "kind": "quantity",
                "start": sample_time,
                "end": sample_time + 3600000,
                "value": 30,
                "unit": "kcal",
                "sourceName": "iPhone",
            },
            {
                "uuid": "60000000-0000-4000-8000-000000000001",
                "type": "HKWorkoutTypeIdentifier",
                "kind": "workout",
                "start": sample_time,
                "end": sample_time + 1800000,
                "workout": {
                    "activityType": "running",
                    "duration": 1800,
                    "totalEnergyKcal": 210,
                    "totalDistanceMeters": 4200,
                },
                "sourceName": "Mi Fitness",
            },
            {
                "uuid": "70000000-0000-4000-8000-000000000001",
                "type": "HKQuantityTypeIdentifierPhysicalEffort",
                "kind": "quantity",
                "start": sample_time,
                "end": sample_time + 500,
                "value": 5.5,
                "unit": "kcal/hr*kg",
                "sourceName": "Mi Fitness",
            },
        ]
    )
    lines = [
        {
            "schemaVersion": 1,
            "clientVersion": "test/1",
            "batchID": batch_id,
            "deviceID": "test-iphone",
            "type": "HKQuantityTypeIdentifierHeartRate",
            "reason": "backfill",
            "exportedAt": end_ms,
            "sampleCount": len(samples),
            "deletionCount": 0,
            "routeCount": 0,
            "seriesCount": 0,
            "aggregateCount": 1,
            "activitySummaryCount": 1,
            "profileCount": 0,
        },
        *samples,
        {
            "aggregate": {
                "type": "HKQuantityTypeIdentifierBodyMass",
                "func": "mostRecent",
                "intervalValue": 1,
                "intervalUnit": "day",
                "deviceFilter": "all",
                "bucketStart": start_ms,
                "bucketEnd": end_ms,
                "value": 72.5,
                "unit": "kg",
            }
        },
        {
            "activitySummary": {
                "date": start_ms,
                "localDate": "2026-10-01",
                "temporalContext": {"timeZoneID": "Asia/Karachi"},
                "moveKcal": 440,
                "exerciseMin": 31,
                "standHours": 10,
            }
        },
    ]
    return ("\n".join(json.dumps(line, separators=(",", ":")) for line in lines) + "\n").encode()


def test_pulshealth_gzip_batch_creates_only_current_aggregates(session, settings):
    body = gzip.compress(_batch("a1000000-0000-4000-8000-000000000101"))
    batch = decode_pulshealth_batch(body, content_encoding="gzip", protocol_header="1")
    result = ingest_pulshealth_batch(session, batch, settings, USER_ID)
    session.commit()

    assert result["accepted"] == 2
    assert result["aggregateSamples"] == 2
    metrics = {row.metric_name: row for row in session.query(Metric).all()}
    assert set(metrics) == {
        "steps",
        "workout_minutes",
        "sleep_duration",
        "sleep_start",
        "sleep_end",
        "sleep_core",
        "sleep_deep",
    }
    assert float(metrics["steps"].value_number) == 6420
    assert float(metrics["workout_minutes"].value_number) == 31
    assert float(metrics["sleep_duration"].value_number) == 7
    assert session.query(ProjectionOutbox).count() == 3
    assert all(event.payload.get("raw_samples_persisted") is False for event in session.query(Event).all())


def test_pulshealth_keeps_broad_insight_metrics_without_raw_samples(session, settings):
    batch = decode_pulshealth_batch(
        _rich_batch("a1000000-0000-4000-8000-000000000105"),
        content_encoding="identity",
        protocol_header="1",
    )
    ingest_pulshealth_batch(session, batch, settings, USER_ID)
    session.commit()

    metrics = {row.metric_name: row for row in session.query(Metric).all()}
    assert float(metrics["heart_rate_average"].value_number) == 70
    assert float(metrics["heart_rate_minimum"].value_number) == 60
    assert float(metrics["heart_rate_maximum"].value_number) == 80
    assert float(metrics["oxygen_saturation_average"].value_number) == 97.5
    assert float(metrics["active_energy"].value_number) == 120
    assert float(metrics["body_weight"].value_number) == 72.5
    assert float(metrics["activity_move"].value_number) == 440
    assert float(metrics["workout_duration"].value_number) == 30
    assert float(metrics["workout_energy"].value_number) == 210
    assert float(metrics["workout_running_sessions"].value_number) == 1
    assert float(metrics["health_physical_effort_average"].value_number) == 5.5
    assert float(metrics["health_physical_effort_latest"].value_number) == 5.5
    assert all(event.payload.get("raw_samples_persisted") is False for event in session.query(Event).all())
    batch_event = session.query(Event).filter_by(event_type="health.sync_batch").one()
    assert "HKQuantityTypeIdentifierHeartRate" in batch_event.payload["health_types"]


def test_pulshealth_keeps_in_bed_distinct_from_sleep_duration(session, settings):
    batch = decode_pulshealth_batch(
        _in_bed_batch("a1000000-0000-4000-8000-000000000106"),
        content_encoding="identity",
        protocol_header="1",
    )
    ingest_pulshealth_batch(session, batch, settings, USER_ID)
    session.commit()

    metrics = {row.metric_name: row for row in session.query(Metric).all()}
    assert float(metrics["time_in_bed"].value_number) == 8
    assert metrics["in_bed_start"].value_text
    assert metrics["in_bed_end"].value_text
    assert "sleep_duration" not in metrics
    batch_event = session.query(Event).filter_by(event_type="health.sync_batch").one()
    assert batch_event.payload["sleep_category_counts"] == {"in_bed": 1}


def test_pulshealth_replay_and_new_daily_aggregate_are_idempotent(session, settings):
    first = decode_pulshealth_batch(
        _batch("a1000000-0000-4000-8000-000000000102", steps=5000),
        content_encoding="identity",
        protocol_header="1",
    )
    ingest_pulshealth_batch(session, first, settings, USER_ID)
    replay = ingest_pulshealth_batch(session, first, settings, USER_ID)
    assert replay["duplicates"] == 2

    updated = decode_pulshealth_batch(
        # HealthKit UUIDs are immutable; a new aggregate does not revise samples.
        _batch("a1000000-0000-4000-8000-000000000103", steps=7000, sleep_hours=7),
        content_encoding=None,
        protocol_header=None,
    )
    ingest_pulshealth_batch(session, updated, settings, USER_ID)
    session.commit()

    steps = session.query(Metric).filter_by(metric_name="steps", source="pulshealth").all()
    sleep = session.query(Metric).filter_by(metric_name="sleep_duration", source="pulshealth").all()
    assert len(steps) == 1 and float(steps[0].value_number) == 7000
    assert len(sleep) == 1 and float(sleep[0].value_number) == 7


def test_pulshealth_rejects_unsupported_protocol():
    with pytest.raises(PulsHealthUnsupportedVersion):
        decode_pulshealth_batch(
            _batch("a1000000-0000-4000-8000-000000000104"),
            content_encoding=None,
            protocol_header="2",
        )
