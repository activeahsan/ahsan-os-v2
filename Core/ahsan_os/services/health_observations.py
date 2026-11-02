"""Source-separated HealthKit sleep and State of Mind, with durable UUID receipts."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import math
from sqlalchemy import select
from ..health_models import HealthObservation
from ..models import utc_now
from ..operational_time import ensure_aware, policy_date_for

SLEEP = 'HKCategoryTypeIdentifierSleepAnalysis'
STAGES = {1: 'sleep_unspecified', 2: 'sleep_awake', 3: 'sleep_core', 4: 'sleep_deep', 5: 'sleep_rem'}


def _hash(value):
    return sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _source(sample):
    name = str(sample.get('sourceName', '')).lower()
    bundle = str(sample.get('sourceBundleID', ''))
    device = sample.get('device') or {}
    key = _hash([bundle, name, device])
    label = 'Mi Fitness' if ('mi fitness' in name or 'xiaomi' in name) else 'Apple Health'
    return key, label


def record_observations(session, batch, settings, origin_event_id=None):
    touched = []
    for sample in batch['samples']:
        sleep = sample.get('type') == SLEEP and sample.get('kind') == 'category'
        mind = sample.get('kind') == 'stateOfMind'
        if not sleep and not mind:
            continue
        sid = _hash([settings.user_id, sample['uuid']])
        existing = session.scalar(select(HealthObservation).where(HealthObservation.user_id == settings.user_id,
            HealthObservation.sample_id == sid).with_for_update())
        start = datetime.fromtimestamp(sample['start'] / 1000, timezone.utc)
        end = datetime.fromtimestamp((sample.get('end') or sample['start']) / 1000, timezone.utc)
        source_key, source_label = _source(sample)
        category, value = None, None
        if sleep:
            category = sample.get('category')
            if isinstance(category, bool) or category not in range(6) or not start < end <= start + timedelta(hours=48):
                raise ValueError('Invalid sleep sample')
        else:
            data = sample.get('stateOfMind')
            if not isinstance(data, dict):
                raise ValueError('Invalid State of Mind sample')
            value = data.get('valence')
            if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or not -1 <= value <= 1:
                raise ValueError('Invalid State of Mind valence')
            raw_kind = data.get('kind')
            category = 2 if raw_kind in (2, 'dailyMood', 'daily_mood') else 1 if raw_kind in (1, 'momentaryEmotion', 'momentary_emotion') else 0
        fingerprint = _hash([source_key, start.isoformat(), end.isoformat(), category, value])
        if existing:
            if existing.deleted_at:
                continue  # A replay cannot resurrect a HealthKit deletion.
            if existing.fingerprint != fingerprint:
                raise ValueError('Conflicting HealthKit sample identity')
            continue
        row = HealthObservation(user_id=settings.user_id, sample_id=sid, fingerprint=fingerprint,
            origin_event_id=origin_event_id,event_id=origin_event_id,
            kind='sleep' if sleep else 'state_of_mind', source_key=source_key, source_label=source_label,
            category=category, value=value, start_at=start, end_at=end)
        session.add(row)
        touched.append(row)
    for deletion in batch['deletions']:
        if deletion['type'] != SLEEP and 'StateOfMind' not in deletion['type']:
            continue
        sid = _hash([settings.user_id, deletion['uuid']])
        row = session.scalar(select(HealthObservation).where(HealthObservation.user_id == settings.user_id,
            HealthObservation.sample_id == sid).with_for_update())
        if row is None:
            row = HealthObservation(user_id=settings.user_id, sample_id=sid,
                kind='sleep' if deletion['type'] == SLEEP else 'state_of_mind')
            session.add(row)
        row.deleted_at = utc_now()
        touched.append(row)
    session.flush()
    return touched


def sleep_sessions(session, settings, start, end):
    from .pulshealth import _merge_intervals
    from .lifecycle import archived_ids
    hidden=archived_ids(session,settings.user_id)
    rows = session.scalars(select(HealthObservation).where(HealthObservation.user_id == settings.user_id,
        HealthObservation.event_id.not_in(hidden) if hidden else True,
        HealthObservation.kind == 'sleep', HealthObservation.deleted_at.is_(None),
        HealthObservation.end_at >= start, HealthObservation.start_at <= end))
    groups = defaultdict(list)
    for row in rows:
        groups[row.source_key].append(row)
    result = []
    for source_key, samples in groups.items():
        for measurement, categories in [('sleep_duration', {1, 3, 4, 5}), ('time_in_bed', {0})]:
            merged = _merge_intervals([(ensure_aware(r.start_at), ensure_aware(r.end_at)) for r in samples if r.category in categories])
            sessions = []
            for interval in merged:
                # A long recorded gap remains visible as a separate session.
                if not sessions or interval[0] - sessions[-1][-1][1] > timedelta(minutes=90):
                    sessions.append([interval])
                else:
                    sessions[-1].append(interval)
            for intervals in sessions:
                duration = sum((b-a).total_seconds() for a, b in intervals) / 3600
                a, b = intervals[0][0], intervals[-1][1]
                observed = [r for r in samples if ensure_aware(r.end_at) >= a and ensure_aware(r.start_at) <= b]
                result.append({'name': measurement, 'value': round(duration, 4), 'unit': 'hours',
                    'event_id':observed[-1].event_id,
                    'start_at': a.isoformat(), 'observed_at': b.isoformat(), 'source': 'pulshealth',
                    'source_label': observed[0].source_label, 'source_partition': source_key,
                    'received_at': max(ensure_aware(r.received_at) for r in observed).isoformat(),
                    'session_type': 'short_session' if duration < 3 else 'main_session',
                    'session_id': _hash([source_key, measurement, a.isoformat(), b.isoformat()])})
    return sorted(result, key=lambda r: (r['observed_at'], r['name']))


def observation_candidates(session, settings, timezone_name, touched):
    from .pulshealth import CandidateMetric
    dated = [r for r in touched if r.start_at and r.end_at]
    if not dated:
        return []
    start = min(ensure_aware(r.start_at) for r in dated) - timedelta(days=2)
    end = max(ensure_aware(r.end_at) for r in dated) + timedelta(days=2)
    groups = defaultdict(list)
    for item in sleep_sessions(session, settings, start, end):
        day = policy_date_for(datetime.fromisoformat(item['observed_at']), timezone_name, settings)
        groups[(day, item['source_partition'], item['name'])].append(item)
    candidates = []
    for (day, source_key, name), group in groups.items():
        a = min(datetime.fromisoformat(r['start_at']) for r in group)
        b = max(datetime.fromisoformat(r['observed_at']) for r in group)
        candidates.append(CandidateMetric(name=name, operational_date=day, start=a, end=b,
            unit='hours', value_number=sum(r['value'] for r in group), merge='source_snapshot',
            provenance={'source_partition': source_key, 'source_label': group[0]['source_label'],
                        'session_count': len(group), 'deduplication': 'healthkit_uuid_source_union',
                        'sample_set_hash':_hash(sorted(r.sample_id for r in session.scalars(select(HealthObservation).where(
                            HealthObservation.user_id==settings.user_id,HealthObservation.source_key==source_key,
                            HealthObservation.deleted_at.is_(None),HealthObservation.end_at>=a,HealthObservation.start_at<=b))))}))
        if name in {'sleep_duration', 'time_in_bed'}:
            prefix = 'sleep' if name == 'sleep_duration' else 'in_bed'
            for metric_name, value_text in [(prefix+'_start', a.isoformat()), (prefix+'_end', b.isoformat())]:
                candidates.append(CandidateMetric(name=metric_name, operational_date=day, start=a, end=b,
                    unit='iso8601', value_text=value_text, provenance={'source_partition': source_key,
                    'source_label': group[0]['source_label']}))
        stage_rows = list(session.scalars(select(HealthObservation).where(
            HealthObservation.user_id == settings.user_id, HealthObservation.source_key == source_key,
            HealthObservation.kind == 'sleep', HealthObservation.deleted_at.is_(None),
            HealthObservation.end_at >= a, HealthObservation.start_at <= b)))
        from .pulshealth import _merge_intervals
        for category, stage_name in STAGES.items():
            intervals = _merge_intervals([(ensure_aware(r.start_at), ensure_aware(r.end_at))
                                         for r in stage_rows if r.category == category])
            if intervals:
                candidates.append(CandidateMetric(name=stage_name, operational_date=day, start=a, end=b,
                    unit='hours', value_number=sum((y-x).total_seconds() for x,y in intervals)/3600,
                    provenance={'source_partition': source_key, 'source_label': group[0]['source_label']}))
    rows = session.scalars(select(HealthObservation).where(HealthObservation.user_id == settings.user_id,
        HealthObservation.kind == 'state_of_mind', HealthObservation.deleted_at.is_(None),
        HealthObservation.start_at.between(start, end)))
    for row in rows:
        candidates.append(CandidateMetric(name='state_of_mind_valence',
            operational_date=policy_date_for(ensure_aware(row.end_at), timezone_name, settings),
            start=ensure_aware(row.start_at), end=ensure_aware(row.end_at), unit='valence_-1_to_1',
            value_number=row.value, merge='replace', provenance={'source_partition': row.source_key,
                'source_label': row.source_label, 'state_of_mind_kind': {1: 'momentary_emotion', 2: 'daily_mood'}.get(row.category, 'unspecified')}))
    # When deletions remove an entire source/day, retain values as evidence but
    # exclude withdrawn observations from current views. Frozen reports are untouched.
    from ..models import Metric, Event
    partitions = {r.source_key for r in dated if r.deleted_at and r.source_key}
    if partitions:
        start_day = policy_date_for(start, timezone_name, settings)
        end_day = policy_date_for(end, timezone_name, settings)
        valid = {(c.operational_date, c.provenance.get('source_partition'), c.name) for c in candidates}
        old = session.scalars(select(Metric).join(Event, Event.event_id == Metric.event_id).where(
            Event.user_id == settings.user_id, Metric.operational_date.between(start_day, end_day)))
        for metric in old:
            partition = (metric.provenance or {}).get('source_partition')
            if partition in partitions and (metric.operational_date, partition, metric.metric_name) not in valid:
                metric.provenance = {**metric.provenance, 'withdrawn_at': utc_now().isoformat()}
    return candidates


def bind_observation_evidence(session,settings,event,metrics):
    # Link current normalized observations to the corresponding aggregate event,
    # retaining their original ingest receipt and immutable numeric fingerprint.
    for metric in metrics:
        partition=metric.provenance.get('source_partition')
        if not partition:continue
        rows=session.scalars(select(HealthObservation).where(HealthObservation.user_id==settings.user_id,
            HealthObservation.source_key==partition,HealthObservation.deleted_at.is_(None),
            HealthObservation.start_at>=metric.start,HealthObservation.end_at<=metric.end))
        for row in rows:row.event_id=event.event_id
