"""Read-only production inspection; encrypted local proposals, never execution.

Uses PostgreSQL's enforced read-only transaction through the existing Railway
connection. No SSH key registration, worker startup, replay or model call.
"""
import argparse
from collections import Counter
from datetime import date, datetime, timezone
import json
from pathlib import Path
import base64
import httpx

from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from ahsan_os.models import Event, ProjectionOutbox, ReportRevision, XPLedger
from ahsan_os.settings import Settings
from ahsan_os.services import worker_recovery as recovery
from ahsan_os.services.conversation_history import encrypt_history
from ahsan_os.services.event_store import canonical_hash
from tools.rollout_conversation_v4 import variables
from tools.verify_staging import _load_secrets


def prepare_via_api(output):
    """Existing authenticated HTTP surface; no direct database access needed."""
    secret = _load_secrets()['CORE_SERVICE_SECRET']
    config = variables('worker')
    settings = Settings(_env_file=None, **{k.lower(): v for k, v in config.items()})
    with httpx.Client(base_url='https://api-production-c68a.up.railway.app',
            headers={'Authorization': 'Bearer ' + secret}, timeout=15, follow_redirects=False) as client:
        page = client.get('/v1/system/jobs', params={'limit': 100})
        page.raise_for_status()
        data = page.json()
        jobs = list(data['jobs'])
        cursor = data.get('next_cursor')
        while cursor and len(jobs) < 500:
            page = client.get('/v1/system/jobs', params={'limit': 100, 'cursor': cursor})
            page.raise_for_status(); data = page.json()
            jobs.extend(data['jobs']); cursor = data.get('next_cursor')
        complete = not cursor and not data.get('possibly_truncated', True)
        compatible = all(j.get('state_fingerprint') for j in jobs)
        eligible = sorted((j for j in jobs if j.get('recovery_disposition') in {'safe_to_resume', 'expired'}),
            key=lambda j: (j['created_at'], j['job_id']))[:recovery.MAX_BATCH]
        batch = None
        if compatible and eligible:
            response = client.get('/v1/system/recovery-manifest',
                params=[('job_id', j['job_id']) for j in eligible])
            response.raise_for_status(); batch = response.json()
        dates = []
        for identity, target in TARGET_DATES.items():
            response = client.get('/v1/events/' + identity)
            response.raise_for_status(); evidence = response.json()
            record = evidence['latest_record']
            dates.append({'original_id': identity, 'target_date': target,
                'latest_id': record['event_id'], 'current_date': record['operational_date'],
                'revision': record['revision'], 'occurred_at_utc': record['occurred_at_utc'],
                'state_fingerprint': canonical_hash(record),
                'existing_xp': 'not independently verified through this read surface'})
    inspection = {'kind': 'OS-010-inspection-only', 'jobs': jobs, 'complete': complete,
        'execution_fingerprints_available': compatible, 'approved': False}
    output = output.resolve(); output.mkdir(parents=True, exist_ok=False)
    for name, body in [('inspection.bin', inspection), ('date-repair.bin',
            {'kind': 'OS-009-review-only', 'events': dates, 'approved': False})]:
        with (output / name).open('xb') as stream:
            stream.write(encrypt_history(json.dumps(body).encode(), settings, purpose='worker_recovery'))
    if batch:
        with (output / 'batch.aosrecovery').open('xb') as stream:
            stream.write(base64.b64decode(batch['encrypted_packet'], validate=True))
    print(json.dumps({'production_writes': 0, 'access': 'existing_authenticated_http',
        'encrypted_artifact_directory': str(output), 'inspected_jobs': len(jobs),
        'complete_queue_inventory': complete, 'approval_ready': bool(batch),
        'batch_fingerprint': batch['fingerprint'] if batch else None,
        'proposed_batch_jobs': len(batch['jobs']) if batch else 0,
        'required_before_approval': None if batch else 'Deploy reviewed inventory endpoint in observation-only release, then refresh manifest.',
        'date_error_records': len(dates), 'xp_verification': 'pending ledger inspection; no awards changed'}))


TARGET_DATES = {
    '530a707f-8b3c-40d2-8e4c-e0dddd101fa3': '2026-10-17',
    'caba2f8a-4ac6-4c71-b3c9-09d181b62d38': '2026-10-17',
    '1d5361b7-a7e5-44b9-b7d0-c50b9439a3d2': '2026-10-17',
    '491e9dfe-5efd-4d2f-92b8-ee4635889085': '2026-10-18',
}


def date_repair_evidence(session, settings):
    """Preparation only: the missing-award repair service is not invoked."""
    rows = []
    for identity, target in TARGET_DATES.items():
        event = session.scalar(select(Event).where(Event.event_id == identity, Event.user_id == settings.user_id))
        if not event:
            raise ValueError('Expected date-repair evidence unavailable')
        awards = list(session.scalars(select(XPLedger).where(XPLedger.event_id == identity)))
        rows.append({'event_id': identity, 'current_date': str(event.operational_date),
            'target_date': target, 'occurred_at': recovery.stamp(event.occurred_at_utc),
            'time_policy_version': event.time_policy_version,
            'payload_fingerprint': canonical_hash(event.payload),
            'current_revision': event.payload.get('revision', 1),
            'existing_awards': [{'xp_id': a.xp_id, 'date': str(a.operational_date),
                'category': a.category, 'points': str(a.points), 'version': a.scoring_version} for a in awards],
            'new_completion_or_additional_award': False})
    totals = session.execute(select(XPLedger.operational_date, XPLedger.category, func.sum(XPLedger.points))
        .join(Event, Event.event_id == XPLedger.event_id).where(Event.user_id == settings.user_id,
            XPLedger.operational_date.in_([date(2026, 10, d) for d in (17, 18, 19)]))
        .group_by(XPLedger.operational_date, XPLedger.category)).all()
    from ahsan_os.models import ReportPeriod
    revisions = session.execute(select(ReportRevision).join(ReportPeriod,
        ReportPeriod.report_id == ReportRevision.report_id).where(ReportPeriod.user_id == settings.user_id)).scalars()
    return {'kind': 'OS-009-review-only', 'owner': settings.user_id, 'events': rows,
        'existing_daily_totals': [{'date': str(day), 'category': cat, 'points': str(points)} for day, cat, points in totals],
        'published_revision_fingerprints': [{'revision_id': r.revision_id,
            'fingerprint': canonical_hash({'content': r.content, 'input_hash': r.input_hash})} for r in revisions],
        'status': 'approval_and_dedicated_date_correction_service_required'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live-readonly', action='store_true', required=True)
    parser.add_argument('--output-directory', type=Path, required=True)
    parser.add_argument('--via-api', action='store_true',
        help='Use existing Core HTTP reads, recording incomplete legacy inventory honestly')
    args = parser.parse_args()
    if args.via_api:
        return prepare_via_api(args.output_directory)
    worker = variables('worker')
    db = variables('Postgres')
    url = db.get('DATABASE_PUBLIC_URL')
    if not url or make_url(url).get_backend_name() not in {'postgresql', 'postgres'}:
        raise ValueError('Existing public PostgreSQL read connection unavailable')
    url = make_url(url).set(drivername='postgresql+psycopg')
    settings = Settings(_env_file=None, **{k.lower(): v for k, v in worker.items()})
    engine = create_engine(url, hide_parameters=True, isolation_level='REPEATABLE READ',
        connect_args={'options': '-c default_transaction_read_only=on -c statement_timeout=15000', 'connect_timeout': 10})
    try:
        with engine.connect() as connection:
            if connection.execute(text('SHOW transaction_read_only')).scalar() != 'on':
                raise ValueError('Read-only transaction was not enforced')
            with Session(connection) as session:
                page = recovery.inventory(session, settings, limit=100)
                jobs = list(page['jobs'])
                while page['next_cursor'] and len(jobs) < 500:
                    page = recovery.inventory(session, settings, limit=100, cursor=page['next_cursor'])
                    jobs.extend(page['jobs'])
                eligible = sorted((j for j in jobs if j['recovery_disposition'] in {'safe_to_resume', 'expired'}),
                    key=lambda j: (j['created_at'], j['job_id']))[:recovery.MAX_BATCH]
                if not eligible:
                    raise ValueError('No automatic recovery candidates; review required')
                encrypted, digest, manifest = recovery.draft(session, settings, [j['job_id'] for j in eligible])
                dates = date_repair_evidence(session, settings)
                inspection = {'kind': 'OS-010-inspection', 'through': page['through'], 'jobs': jobs,
                    'backlog_after_bound': bool(page['next_cursor']), 'date_error_holds': sorted(recovery.DATE_REPAIR_HOLDS)}
                blobs = {'inspection.bin': encrypt_history(json.dumps(inspection).encode(), settings, purpose='worker_recovery'),
                    'batch.aosrecovery': encrypted,
                    'date-repair.bin': encrypt_history(json.dumps(dates).encode(), settings, purpose='worker_recovery')}
                # Read-only DB transaction is always rolled back; artifacts stay encrypted locally.
            connection.rollback()
    finally:
        engine.dispose()
    output = args.output_directory.resolve()
    output.mkdir(parents=True, exist_ok=False)
    for name, value in blobs.items():
        with (output / name).open('xb') as stream:
            stream.write(value)
    print(json.dumps({'production_transaction_readonly': True, 'production_writes': 0,
        'encrypted_artifact_directory': str(output), 'inspected_jobs': len(jobs),
        'backlog_after_bound': inspection['backlog_after_bound'],
        'dispositions': dict(Counter(j['recovery_disposition'] for j in jobs)),
        'proposed_batch_jobs': len(manifest['jobs']), 'batch_fingerprint': digest,
        'approval_expires_at': manifest['expires_at'], 'approved': False,
        'date_error_records': len(dates['events']),
        'existing_award_total': sum(float(a['points']) for e in dates['events'] for a in e['existing_awards'])}))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(json.dumps({'preparation_failed': True, 'category': type(exc).__name__,
                          'production_mutation_attempted': False}))
        raise SystemExit(1) from None
