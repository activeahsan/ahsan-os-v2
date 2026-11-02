# AhsanSync Shortcut (retired)

`AhsanSync` was the planned no-app health bridge for V2. It has been replaced by the free PulsHealth bridge and is retained here only as historical implementation context. Do not configure the Shortcut for the current staging pilot.

## Inputs

- Sleep samples for the most recent completed sleep window.
- Step-count samples for the current operating day.
- Workout duration when Apple Health exposes it reliably.
- The iPhone timezone as advisory metadata only.

## Local aggregation

1. Sum overlapping sleep samples without double-counting time.
2. Sum steps from Apple Health's aggregate result, not individual samples.
3. Keep `null` when protected Health data is unavailable; never send zero as a substitute.
4. Create a stable `submission_id` from metric, source, start, end, and values so wake and fallback runs deduplicate.

## Request

Send `POST https://<CORE>/v1/ingest/health` with `Authorization: Bearer <HEALTH_INGEST_SECRET>` and JSON:

```json
{
  "submission_id": "health-2026-09-29-apple-health",
  "timezone": "Asia/Karachi",
  "attempted_at": "2026-09-29T06:00:00Z",
  "metrics": [
    {
      "name": "sleep_duration",
      "value": 7.25,
      "unit": "hours",
      "start_at": "2026-09-28T20:00:00Z",
      "end_at": "2026-09-29T03:15:00Z",
      "source": "apple_health"
    },
    {
      "name": "steps",
      "value": 6420,
      "unit": "count",
      "start_at": "2026-09-28T01:00:00Z",
      "end_at": "2026-09-29T06:00:00Z",
      "source": "apple_health"
    }
  ]
}
```

## Automations

- Run after the Sleep/Wake event.
- Run again at 12:45 local time as a fallback.
- Permit both automations to run without asking.
- If the phone is locked and Health data is inaccessible, record a failed attempt locally and let the 13:00 Telegram check-in offer the launch link.

The system will not silently change travel mode from the reported phone timezone.
