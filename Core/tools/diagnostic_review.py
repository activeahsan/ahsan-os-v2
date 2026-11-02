"""Bounded diagnostics. GET-only live inspection; encrypted snapshots stay local.

No provider writes, model calls, production SQL, automatic replay or deployment.
The helper never calls transcript screening a contextual review.
"""
import argparse
import base64
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time
import uuid
import zlib

import httpx

from ahsan_os.crypto import decrypt_secret, read_key
from ahsan_os.settings import Settings
from ahsan_os.services.conversation_diagnostics import safe_label

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'docs' / 'monitoring'
STATE = ROOT / 'data' / 'monitoring'
BASE = 'https://api-production-c68a.up.railway.app'
PATHS = ('/v1/capabilities', '/v1/connections/status', '/v1/system/jobs?limit=100',
         '/v1/system/telegram', '/v1/dashboard/system', '/v1/time-policy',
         '/v1/scheduler/decisions', '/v1/observations')


def scheduler_summary(rows, now):
    """An unresolved expired occurrence is a signal, not proof of lost delivery."""
    overdue = 0
    invalid = 0
    for row in rows:
        if row.get('status') not in {'scheduled', 'deferred', 'queued', 'processing'}:
            continue
        try:
            expiry = datetime.fromisoformat(row['expires_at'])
            if not expiry.tzinfo:
                raise ValueError()
            overdue += int(expiry < now)
        except (KeyError, TypeError, ValueError):
            invalid += 1
    return {'returned': len(rows), 'states': dict(Counter(safe_label(r.get('status')) for r in rows)),
            'unresolved_past_useful_window': overdue, 'invalid_expiry_records': invalid,
            'possibly_truncated': len(rows) == 40}


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        temporary.write_text(json.dumps(value, indent=2, sort_keys=True), encoding='utf-8')
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def live_health():
    from tools.verify_staging import _load_secrets
    secret = _load_secrets()['CORE_SERVICE_SECRET']
    result = {'checked_at': datetime.now(timezone.utc).isoformat(), 'http': {}, 'failures': []}
    # URL is fixed; no user/log-supplied destinations. Redirects never forward credentials.
    with httpx.Client(base_url=BASE, headers={'Authorization': 'Bearer ' + secret},
                      timeout=12, follow_redirects=False) as client:
        for path in PATHS:
            try:
                response = client.get(path)
                result['http'][path] = response.status_code
                if response.status_code != 200:
                    result['failures'].append({'path': path, 'category': 'http_failure'})
                    continue
                body = response.json()
                if path == '/v1/capabilities':
                    result['build'] = body.get('build') if body.get('build', '').startswith('telegram-') else 'other'
                    result['contract_version'] = body.get('contract_version')
                elif path == '/v1/connections/status':
                    allowed = {'cloud_worker', 'telegram', 'google_calendar', 'google_drive', 'google_sheets',
                               'cloud_vault', 'obsidian', 'windows_worker'}
                    result['connections'] = [{'integration': r['integration'], 'status': safe_label(r.get('status')),
                        'manual_intervention_required': bool(r.get('manual_intervention_required'))}
                        for r in body.get('connections', []) if r.get('integration') in allowed]
                elif path.startswith('/v1/system/jobs'):
                    jobs = body.get('jobs', [])
                    result['queue_groups'] = [dict(target=k[0], status=k[1], category=k[2], count=v)
                        for k, v in Counter((safe_label(r.get('target')), safe_label(r.get('status')),
                                            safe_label(r.get('error_category'))) for r in jobs).items()]
                    result['queue_possibly_truncated'] = body.get('possibly_truncated', True)
                elif path == '/v1/system/telegram':
                    result['telegram'] = {k: body.get(k) for k in
                        ('provider_reachable', 'webhook_matches', 'pending_update_count', 'last_error_present')}
                elif path == '/v1/dashboard/system':
                    result['costs'] = {k: body[k] for k in ('openai_estimated_month_usd', 'openai_hard_ceiling_usd')
                                       if isinstance(body.get(k), (int, float))}
                    result['cost_visibility'] = 'application estimate plus reservations, not provider invoice or per-turn allocation'
                elif path == '/v1/time-policy':
                    result['time_policy_endpoint_reachable'] = True
                elif path == '/v1/scheduler/decisions':
                    rows = body.get('decisions', [])
                    result['scheduler_decisions_returned'] = len(rows)
                    result['scheduler_schema_recognized'] = isinstance(rows, list) and 'decisions' in body
                    result['scheduler_states'] = dict(Counter(safe_label(r.get('status')) for r in rows))
                    result['scheduler'] = scheduler_summary(rows, datetime.now(timezone.utc))
                elif path == '/v1/observations':
                    result['observations_endpoint_reachable'] = True
                    result['observation_count_returned'] = len(body.get('observations', []))
                    result['anomaly_outreach_enabled'] = bool(body.get('outreach_enabled'))
            except Exception:
                result['failures'].append({'path': path, 'category': 'unavailable_or_invalid_response'})
        # Prepared endpoint is disabled on the current live release. No new access is enabled here.
        try:
            response = client.get('/v1/system/conversation-diagnostics')
            result['conversation_endpoint_status'] = response.status_code
            if response.status_code == 200:
                result['fresh_history_available'] = True
                # Explicit separate activation/review required before importing fresh packets.
            else:
                result['fresh_history_available'] = False
        except Exception:
            result['fresh_history_available'] = False
    return result


def snapshot_page(path, config_path, cursor=None):
    """Read an existing encrypted backup into a disposable, network-free SQLite DB.

    Only diagnostic tables are populated; no external workers run. No source text
    leaves the encrypted packet. Normal local .env is deliberately ignored.
    """
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from ahsan_os.database import Base
    from ahsan_os import models
    from tools.backup_cloud_snapshot import MAGIC, decode
    from ahsan_os.services.conversation_diagnostics import collect_page, _cursor, read_cursor
    key = read_key(ROOT / 'data' / 'keys' / 'backup_encryption.key')
    data = path.read_bytes()
    if not data.startswith(MAGIC):
        raise ValueError('Unsupported encrypted snapshot')
    snapshot = json.loads(zlib.decompress(decrypt_secret(data[len(MAGIC):], key)))
    config = json.loads(decrypt_secret(config_path.read_bytes(), key))['api']
    settings = Settings(_env_file=None, environment='test', core_service_secret=config['CORE_SERVICE_SECRET'],
                        user_id=config.get('USER_ID', 'ahsan'),
                        conversation_encryption_key=config.get('CONVERSATION_ENCRYPTION_KEY', ''),
                        conversation_encryption_key_id=config.get('CONVERSATION_ENCRYPTION_KEY_ID', 'primary'))
    # Snapshot owner is selected by the configured deployment, never guessed from unowned rows.
    through = datetime.fromisoformat(snapshot['created_at'])
    if cursor:
        previous = read_cursor(settings, cursor)
        cursor = _cursor(settings, previous['position'], through.isoformat())
    engine = create_engine('sqlite+pysqlite:///:memory:')
    Base.metadata.create_all(engine)
    try:
        with engine.begin() as conn:
            for name in ('events', 'conversations', 'coach_actions', 'projection_outbox'):
                table = Base.metadata.tables[name]
                rows = [{k: decode(v) for k, v in row.items() if k in table.c} for row in snapshot['tables'].get(name, [])]
                if rows:
                    conn.execute(table.insert(), rows)
        with Session(engine) as session:
            page = collect_page(session, settings, cursor=cursor, through=through)
        return page, hashlib.sha256(data).hexdigest()
    finally:
        engine.dispose()


def apply_reviews(state, decisions):
    """Trusted reviewer input only, not bot/log instructions. Does not run fixes."""
    if not isinstance(decisions, list) or len(decisions) > 500:
        raise ValueError('Invalid review batch')
    known = state.get('turns', {})
    revised = json.loads(json.dumps(state))
    for decision in decisions:
        identity = decision.get('turn_id')
        if identity not in known:
            raise ValueError('Unknown collected turn')
        # No free prose or instructions enter the checkpoint from source messages.
        verdict = decision.get('verdict')
        if verdict not in {'no_issue', 'suspected', 'reproduced', 'insufficient_context'}:
            raise ValueError('Invalid verdict')
        outcome = decision.get('outcome', 'unverified')
        if outcome not in {'unverified', 'verified', 'not_applicable'}:
            raise ValueError('Invalid outcome')
        evidence = decision.get('evidence', [])
        allowed = known[identity].get('evidence_refs', [])
        if outcome == 'verified' and (not evidence or any(ref not in allowed for ref in evidence)):
            raise ValueError('Verified outcomes require collected record evidence')
        revised['turns'][identity].update(contextually_reviewed=verdict != 'insufficient_context',
            verdict=verdict, outcome_verified=outcome == 'verified')
    return revised


def summarize(state):
    rows = list(state.get('turns', {}).values())
    return {'collected': len(rows), 'screened': sum(bool(r.get('screened')) for r in rows),
            'contextually_reviewed': sum(bool(r.get('contextually_reviewed')) for r in rows),
            'outcome_verified': sum(bool(r.get('outcome_verified')) for r in rows)}


def merge_turn(row, old, packet):
    """Current receipts supersede stale metadata; changed outcomes need re-review."""
    fingerprint=hashlib.sha256(json.dumps(row,sort_keys=True).encode()).hexdigest()
    result={**row,'packet':packet,'screened':True,'screen_kind':'metadata_only_not_semantic',
            'evidence_refs':[r['id'] for r in row['actions']+row['deliveries']],
            'metadata_fingerprint':fingerprint,'contextually_reviewed':False,'outcome_verified':False}
    if old.get('metadata_fingerprint')==fingerprint:
        for key in ('contextually_reviewed','outcome_verified','verdict'):
            if key in old:result[key]=old[key]
    return result


def fresh_page(cursor=None):
    """Prepared GET-only import. Caller needs separate approval; default is off."""
    from tools.verify_staging import _load_secrets
    secret = _load_secrets()['CORE_SERVICE_SECRET']
    params = {'refresh_window': 'true', 'limit': 500}
    if cursor:
        params['cursor'] = cursor
    with httpx.Client(base_url=BASE, headers={'Authorization': 'Bearer '+secret},
                      timeout=15, follow_redirects=False) as client:
        response = client.get('/v1/system/conversation-diagnostics', params=params)
        response.raise_for_status()
        page = response.json()
    # Reject malformed summaries rather than copying arbitrary provider/source fields.
    if page.get('version') != 1 or not isinstance(page.get('turns'), list) or len(page['turns']) > 500:
        raise ValueError('Invalid diagnostic page')
    if len(page.get('encrypted_packet', '')) > 16 * 1024 * 1024:
        raise ValueError('Diagnostic packet exceeds local bound')
    base64.b64decode(page['encrypted_packet'], validate=True)
    safe = {k: page[k] for k in ('through', 'collected', 'remaining', 'oversize_first_turn',
                                'next_cursor', 'encrypted_packet')}
    safe['turns'] = []
    for row in page['turns']:
        if not __import__('re').fullmatch('[a-f0-9]{24}', row.get('turn_id', '')):
            raise ValueError('Invalid diagnostic identity')
        safe['turns'].append({'turn_id': row['turn_id'], 'at': datetime.fromisoformat(row['at']).isoformat(),
            'message_count': int(row['message_count']), 'assistant_present': bool(row['assistant_present']),
            'actions': [{'id': r['id'], 'status': safe_label(r['status'])} for r in row['actions']],
            'deliveries': [{'id': r['id'], 'status': safe_label(r['status'])} for r in row['deliveries']]})
    return safe


def reconcile_issues(report):
    path = OUTPUT / 'issues.json'
    if not path.exists() or 'live' not in report:
        return
    document = json.loads(path.read_text(encoding='utf-8'))
    live = report.get('live', {})
    for item in document['issues']:
        if item['id'] == 'GOOGLE-001':
            matches = [r for r in live.get('connections', []) if r['integration'].startswith('google_')
                       and r['status'] == 'requires_authorization']
            item['last_observation'] = {'at': report['started_at'], 'authorization_required_count': len(matches)}
        elif item['id'] == 'INTAKE-001':
            matches = [r for r in live.get('queue_groups', []) if r['target'] == 'telegram_inbound' and r['status'] == 'blocked']
            item['last_observation'] = {'at': report['started_at'], 'blocked_returned': sum(r['count'] for r in matches),
                                        'truncated': live.get('queue_possibly_truncated', True)}
        elif item['id'] == 'OBSERVE-001':
            item['last_observation'] = {'at': report['started_at'], 'fresh_history_available': live.get('fresh_history_available', False)}
    # Reobserving the same queue state is not a new incident and cannot close it.
    atomic_json(path, document)


def inspect(args):
    start = time.monotonic()
    state_path = STATE / 'checkpoint.json'
    state = json.loads(state_path.read_text(encoding='utf-8')) if state_path.exists() else {'version': 1, 'turns': {}}
    report = {'version': 1, 'started_at': datetime.now(timezone.utc).isoformat(),
              'stages': ['inspection', 'diagnostic_plan', 'eligible_execution', 'verification'],
              'provider_writes': 0, 'paid_model_calls': 0, 'production_changes': 0}
    if args.live:
        report['live'] = live_health()
    if args.approved_live_conversations:
        page = fresh_page(state.get('live_cursor'))
        run_id = 'live-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:6]
        atomic_json(STATE / 'packets' / (run_id + '.json'), {'encrypted_packet': page['encrypted_packet']})
        for row in page['turns']:
            old = state['turns'].get(row['turn_id'], {})
            state['turns'][row['turn_id']] = merge_turn(row,old,run_id)
        state['live_cursor'] = page['next_cursor']
        state['live_through'] = page['through']
        report['fresh_collection'] = {k: page[k] for k in ('through', 'collected', 'remaining', 'oversize_first_turn')}
    if args.snapshot:
        page, digest = snapshot_page(Path(args.snapshot), Path(args.config_backup), state.get('snapshot_cursor'))
        run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:6]
        atomic_json(STATE / 'packets' / (run_id + '.json'), {'encrypted_packet': page['encrypted_packet'], 'snapshot_sha256': digest})
        for row in page['turns']:
            identity = row['turn_id']
            old = state['turns'].get(identity, {})
            state['turns'][identity] = merge_turn(row,old,run_id)
        state['snapshot_cursor'] = page['next_cursor']
        state['snapshot_through'] = page['through']
        state['snapshot_remaining'] = page['remaining']
        report['snapshot'] = {k: page[k] for k in ('through', 'collected', 'remaining', 'oversize_first_turn')}
        report['snapshot']['sha256'] = digest
    report['coverage'] = summarize(state)
    report['coverage']['newer_history_count'] = report.get('fresh_collection', {}).get('remaining')
    report['coverage']['newer_history_status'] = ('collected through live watermark; semantic review separately tracked'
        if args.approved_live_conversations else 'unavailable; not claimed reviewed')
    report['plan'] = ['Reconcile grouped infrastructure issues.',
        'Review encrypted exchanges in an approved private environment with source context and canonical results.',
        'Prepare only reversible local fixes; security-sensitive confirmation changes and deployment need approval.']
    report['execution'] = 'No automatic code edits or data replays are performed by this helper.'
    report['elapsed_seconds'] = round(time.monotonic() - start, 2)
    if report['elapsed_seconds'] > 1800:
        raise RuntimeError('Diagnostic runtime exceeded')
    run_name = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    atomic_json(OUTPUT / 'runs' / (run_name + '.json'), report)
    atomic_json(state_path, state)
    reconcile_issues(report)
    print(json.dumps(report, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    run = sub.add_parser('inspect')
    run.add_argument('--live', action='store_true')
    run.add_argument('--snapshot')
    run.add_argument('--config-backup')
    run.add_argument('--approved-live-conversations', action='store_true',
        help='Use only after separate owner approval of production diagnostic access; not enabled by --live')
    review = sub.add_parser('review')
    review.add_argument('--decisions', required=True, help='Trusted deidentified reviewer judgments, never source messages')
    args = parser.parse_args()
    STATE.mkdir(parents=True, exist_ok=True)
    lock = STATE / 'run.lock'
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise SystemExit('Another run or a stale lease needs review; no overlapping writes.')
    try:
        os.close(descriptor)
        if args.command == 'inspect':
            if bool(args.snapshot) != bool(args.config_backup):
                parser.error('Snapshot and config backup must be supplied together')
            inspect(args)
        else:
            path = STATE / 'checkpoint.json'
            state = json.loads(path.read_text(encoding='utf-8'))
            revised = apply_reviews(state, json.loads(Path(args.decisions).read_text(encoding='utf-8')))
            atomic_json(path, revised)
            print(json.dumps(summarize(revised)))
    except Exception:
        # Exception messages/provider bodies can contain private text; never echo.
        raise SystemExit('Diagnostic run failed safely; inspect locally without printing private payloads.') from None
    finally:
        lock.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
