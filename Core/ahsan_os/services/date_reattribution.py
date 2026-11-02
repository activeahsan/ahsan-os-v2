"""OS-009 operator-only attribution correction; never a model or replay tool.

Does not manufacture an occurrence timestamp from a date-only owner statement.
Original dates/payloads and ledger identities remain in encrypted repair evidence.
Caller owns the transaction; deployment and applying a reviewed plan are separate.
"""
from datetime import date, datetime, timedelta
from decimal import Decimal
from sqlalchemy import select
from ..models import CoachAction, Commitment, Event, Metric, ProjectionOutbox, XPLedger, utc_now
from ..operational_time import ensure_aware
from .chatgpt_gateway import pack, unpack
from .event_store import canonical_hash
from .owner_lock import lock_owner
from .permissions import policy_fingerprint, require
from .scoring import CATEGORY_CAPS, SCORING_VERSION
from .worker_recovery import DATE_REPAIR_TARGETS, job_fingerprint, runtime_fingerprint


def _snapshot(session, settings, targets):
    events = []
    days = set(targets.values())
    for identity, target in sorted(targets.items()):
        event = session.get(Event, identity, populate_existing=True)
        if not event or event.user_id != settings.user_id:
            raise ValueError('Repair target unavailable')
        if event.supersedes_event_id or session.scalar(select(Event.event_id).where(Event.supersedes_event_id == identity)):
            raise ValueError('Supersession requires separate repair review')
        if session.scalar(select(Metric.metric_id).where(Metric.event_id == identity)):
            raise ValueError('Measured intervals require a separate correction')
        if session.scalar(select(Commitment.commitment_id).where(
                (Commitment.event_id == identity) | (Commitment.evidence_event_id == identity))):
            raise ValueError('Commitment-linked record requires separate review')
        days.add(str(event.operational_date))
        awards = list(session.scalars(select(XPLedger).where(XPLedger.event_id == identity).order_by(XPLedger.xp_id)
            .execution_options(populate_existing=True)))
        if any(a.scoring_version != SCORING_VERSION or a.category not in CATEGORY_CAPS or a.points < 0
               or a.operational_date != event.operational_date for a in awards):
            raise ValueError('Unsupported or inconsistent existing award')
        jobs = list(session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.event_id == identity).order_by(ProjectionOutbox.job_id)
            .execution_options(populate_existing=True)))
        if any(j.status == 'processing' or j.locked_at for j in jobs):
            raise ValueError('Projection is in flight')
        events.append({'id': identity, 'old_date': str(event.operational_date), 'new_date': target,
            'event_fingerprint': canonical_hash({c.name: getattr(event,c.name) for c in Event.__table__.columns}),
            'payload': event.payload, 'occurred_at': ensure_aware(event.occurred_at_utc).isoformat(),
            'policy': event.time_policy_version, 'privacy': event.privacy_class,
            'awards': [{'id': a.xp_id, 'points': str(a.points), 'category': a.category,
                'version': a.scoring_version, 'date': str(a.operational_date), 'evidence': a.evidence} for a in awards],
            'jobs': [{'id': j.job_id, 'fingerprint': job_fingerprint(j, session), 'status': j.status} for j in jobs]})
    ledger = list(session.scalars(select(XPLedger).join(Event, XPLedger.event_id == Event.event_id).where(
        Event.user_id == settings.user_id, XPLedger.operational_date.in_([date.fromisoformat(d) for d in days]))
        .order_by(XPLedger.xp_id).execution_options(populate_existing=True)))
    totals = {}
    for award in ledger:
        destination = targets.get(award.event_id, str(award.operational_date))
        key = (destination, award.scoring_version, award.category)
        totals[key] = totals.get(key, Decimal(0)) + award.points
    for (_, version, category), total in totals.items():
        if version == SCORING_VERSION and category in CATEGORY_CAPS and total > CATEGORY_CAPS[category]:
            raise ValueError('Reattribution would exceed a daily XP cap; review instead of reducing awards')
    return {'events': events, 'day_ledger': [{'id': a.xp_id, 'event': a.event_id,
        'date': str(a.operational_date), 'category': a.category, 'version': a.scoring_version,
        'points': str(a.points)} for a in ledger]}


def prepare(session, settings, targets):
    """Read-only exact plan. Only the four approved-for-investigation identities."""
    require(session, settings, 'corrections')
    if not targets or len(targets) > 4 or any(DATE_REPAIR_TARGETS.get(k) != v for k, v in targets.items()):
        raise ValueError('Targets differ from the frozen OS-009 inventory')
    snapshot = _snapshot(session, settings, targets)
    if any(e['old_date']==e['new_date'] for e in snapshot['events']):
        raise ValueError('Target already has this date; inspect original repair receipt')
    from .conversation_contract import BUILD
    plan = {'version': 1, 'owner': settings.user_id, 'targets': targets, 'snapshot': snapshot,
        'build': BUILD, 'runtime': runtime_fingerprint(settings),
        'policy': policy_fingerprint(session, settings), 'expires_at': (utc_now()+timedelta(minutes=30)).isoformat(),
        'scope': 'date attribution and existing XP only; occurrence instants and frozen reports unchanged'}
    return {'fingerprint': canonical_hash(plan), 'ciphertext': pack(plan, settings),
        'counts': {'events': len(snapshot['events']), 'existing_awards': sum(len(e['awards']) for e in snapshot['events'])},
        'notice': 'Not applied. Original occurrence times remain evidence, not verified actual intervals. Projection holds remain.'}


def apply(session, settings, prepared, *, approved_fingerprint, verified_backup_digest, production_approved=False):
    require(session, settings, 'corrections')
    if not production_approved or settings.worker_execution_mode != 'observe':
        raise ValueError('Separate repair approval and observation mode required')
    if len(verified_backup_digest) != 64 or any(c not in '0123456789abcdef' for c in verified_backup_digest):
        raise ValueError('Verified recovery-anchor digest required')
    lock_owner(session, settings.user_id)
    plan = unpack(prepared['ciphertext'], settings)
    digest = canonical_hash(plan)
    if digest != approved_fingerprint or digest != prepared['fingerprint'] or plan['owner'] != settings.user_id:
        raise ValueError('Repair approval mismatch')
    key = 'os009-reattribution:'+digest
    previous = session.scalar(select(CoachAction).where(CoachAction.user_id == settings.user_id, CoachAction.idempotency_key == key))
    if previous:
        return unpack(previous.proposal['result'], settings)
    if ensure_aware(utc_now()) > ensure_aware(datetime.fromisoformat(plan['expires_at'])):
        raise ValueError('Repair preview expired')
    if plan['policy'] != policy_fingerprint(session, settings):
        raise ValueError('Permissions changed')
    from .conversation_contract import BUILD
    if plan['build'] != BUILD or plan['runtime'] != runtime_fingerprint(settings):
        raise ValueError('Build or destination/time configuration changed')
    if any(DATE_REPAIR_TARGETS.get(k) != v for k,v in plan['targets'].items()):
        raise ValueError('Repair scope changed')
    if canonical_hash(_snapshot(session, settings, plan['targets'])) != canonical_hash(plan['snapshot']):
        raise ValueError('Records, day caps or projection state changed; regenerate review')
    with session.begin_nested():
        for item in plan['snapshot']['events']:
            event = session.get(Event, item['id'])
            event.operational_date = date.fromisoformat(item['new_date'])
            event.payload = {**event.payload, 'date_reattribution': {'repair': digest,
                'original_date': item['old_date'], 'basis': 'owner_reported_date',
                'occurrence_time_verified': False}, 'revision': int(event.payload.get('revision', 1))+1}
            for award in item['awards']:
                session.get(XPLedger, award['id']).operational_date = event.operational_date
        result = {'state': 'canonical_attribution_corrected', 'event_ids': sorted(plan['targets']),
            'new_events': 0, 'new_awards': 0, 'frozen_reports_changed': False,
            'projections': 'held_pending_separate_review', 'occurrence_times': 'unchanged_unverified'}
        session.add(CoachAction(user_id=settings.user_id, action_type='date_reattribution',
            idempotency_key=key, status='completed', confirmed_at=utc_now(), proposal={
                'evidence': prepared['ciphertext'], 'backup_digest': verified_backup_digest,
                'fingerprint': digest, 'result': pack(result, settings)}))
        session.flush()
    return result


def main():
    """Run only inside the approved operator environment, not a model tool."""
    import argparse
    import json
    from pathlib import Path
    parser=argparse.ArgumentParser(description='Apply one separately approved OS-009 attribution manifest')
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--fingerprint',required=True)
    parser.add_argument('--verified-backup-digest',required=True)
    parser.add_argument('--production-approved',action='store_true',required=True)
    args=parser.parse_args()
    if args.manifest.stat().st_size>250000:raise ValueError('Repair manifest exceeds bound')
    prepared=__import__('json').loads(args.manifest.read_text(encoding='utf-8'))
    from ..settings import get_settings
    from ..database import SessionLocal
    with SessionLocal() as session:
        result=apply(session,get_settings(),prepared,approved_fingerprint=args.fingerprint,
            verified_backup_digest=args.verified_backup_digest,production_approved=args.production_approved)
        session.commit()
        print(json.dumps({'state':result['state'],'event_count':len(result['event_ids']),
            'new_events':0,'new_awards':0,'projections_released':False}))


if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(__import__('json').dumps({'repair_failed':True,'category':type(exc).__name__}))
        raise SystemExit(1) from None
