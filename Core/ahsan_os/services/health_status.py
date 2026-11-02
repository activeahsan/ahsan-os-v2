"""Observed integration capabilities; missing metrics are never inferred as zero."""
from datetime import date, datetime, timedelta, timezone
from ..models import ConnectionStatus
from ..operational_time import ensure_aware
from .dashboard import metric_records, clock_metadata
from .metric_resolution import preferred_measurement


def health_status(session, settings):
    clock = clock_metadata(session, settings)
    connection = session.get(ConnectionStatus, 'apple_health')
    received = set((connection.details or {}).get('metrics_received', [])) if connection else set()
    today = date.fromisoformat(clock['operational_date'])
    rows = metric_records(session, settings, max(date(2026,7,1),today-timedelta(days=366)),today)
    received.update(r['name'] for r in rows if r['is_current'] and r['measurement_source'] in {'pulshealth','apple_health','mi_fitness','health'})
    synced = ensure_aware(connection.last_success_at) if connection and connection.last_success_at else None
    recent_sync = bool(synced and datetime.now(timezone.utc)-synced < timedelta(hours=24))
    core = ['steps', 'sleep_duration', 'time_in_bed', 'heart_rate_avg', 'body_weight',
            'lean_body_mass', 'state_of_mind_valence', 'workout_minutes', 'oxygen_saturation',
            'respiratory_rate', 'sleep_core', 'sleep_deep', 'sleep_rem', 'sleep_score']
    capabilities = []
    for metric in core:
        status = 'received' if metric in received else 'not_observed' if recent_sync else 'needs_investigation'
        detail = 'Available when the phone exports this measurement.'
        if metric in {'sleep_duration','sleep_core','sleep_deep','sleep_rem','sleep_score'} and 'time_in_bed' in received and 'sleep_duration' not in received and metric not in received:
            status = 'not_exported'
            detail = 'Only Time in Bed has reached this integration; Mi Fitness may retain richer sleep data.'
        capabilities.append({'metric': metric, 'status': status, 'detail': detail})
    latest = {name: preferred_measurement(rows, name) for name in ['body_weight','lean_body_mass','state_of_mind_valence']}
    return {**clock, 'last_sync': synced.isoformat() if synced else None,
        'capabilities': capabilities, 'latest_observations': latest,
        'backfill_start': '2026-07-01',
        'backfill_instruction': 'Export the available history from July 1 in PulsHealth. Existing records retain their actual measurement dates.'}
