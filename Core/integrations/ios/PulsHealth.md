# PulsHealth Bridge

PulsHealth is the zero-cost Apple Health bridge for Ahsan OS V2. The iOS app is paired directly with the existing Ahsan Core API; the separate PulsHealth Docker stack is not used.

## Pairing

- Server base URL: `https://api-production-c68a.up.railway.app`
- PulsHealth appends `/v1/batches` to this base URL.
- Authentication uses the existing scoped health-ingestion bearer secret.
- The pairing user ID is `PULSHEALTH_USER_ID` (default: `5ea4d000-0000-4000-8000-000000000001`).
- Pairing material must be generated and displayed locally. Never paste the token or pairing payload into chat, logs, Obsidian, or Sheets.

Pairing payload format:

```text
puls://pair?url=<percent-encoded-core-url>&token=<percent-encoded-token>&user=<uuid>
```

## Enabled data

PulsHealth may read all user-authorized HealthKit types. Ahsan Core retains only analysis-ready summaries from useful types:

- Sleep duration, timing, and stages.
- Steps, exercise/move/stand minutes, energy, distance, flights, and activity rings.
- Heart-rate average/minimum/maximum, resting heart rate, HRV, oxygen saturation, respiratory rate, VO2 max, and walking heart-rate average when available.
- Workout count, duration, energy, distance, and activity-type counts.
- Body weight, BMI, body-fat percentage, lean mass, and sleeping wrist temperature when available.

Selections with no HealthKit samples remain absent rather than becoming zero. Prefer one-day, all-device aggregates in PulsHealth because HealthKit can consolidate overlapping device sources more accurately than a receiver can.

## Cloud privacy behavior

- Raw PulsHealth request bodies are held in memory only.
- Raw HealthKit samples are not persisted.
- High-frequency samples are summarized in memory before persistence.
- Sleep intervals are merged in memory into timing, duration, and stage totals.
- GPS routes, workout series points, ECG waveforms, heartbeat arrays, profile identity, medication, reproductive, nutrition, and state-of-mind payloads are not persisted.
- Immutable events store only approved aggregate values and provenance.
- PostgreSQL retains one current metric projection per metric and operational day.

## Reliability

- Replayed batch IDs are idempotent.
- Locked-phone HealthKit failures remain missing, never zero.
- PulsHealth catches up after the phone is unlocked or the app is reopened.
- Do not force-quit PulsHealth during the pilot.
- The seven-day pilot succeeds when at least six days reconcile and missing days remain unknown.

## Pilot baseline (2026-10-01)

- First backfill fully settled with zero pending jobs and zero job errors.
- Core received activity summaries, heart-rate summaries, steps, walking/running distance, and workout records.
- The dashboard exposed 77 metric points across 19 covered days.
- A manual Sleep Analysis replay delivered 272 category samples. HealthKit `inBed` intervals are retained as time-in-bed metrics and are not mislabeled as asleep duration; genuine asleep/core/deep/REM samples produce the corresponding sleep metrics.
- Blood oxygen, HRV, and other selected categories were not present in the received HealthKit batches. Selection in PulsHealth authorizes reading; it cannot create data that Mi Fitness did not write to Apple Health.
- During the pilot, missing categories remain unknown while source availability and permissions are checked separately.
