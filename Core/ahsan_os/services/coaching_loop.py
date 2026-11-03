"""Owner-private coaching evidence, approved reviews and evidence-linked quests.

No inference provider, extra scheduler or XP writer. Canonical mutations enter
only through the existing exact-preview transaction; history remains encrypted.
"""
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from statistics import median
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from ..models import CoachAction, Event, ReportPeriod, ReportRevision, utc_now
from ..operational_time import ensure_aware
from ..privacy import deterministic_privacy
from .accountability import body, private_rows, store
from .dashboard import metric_records, gamification
from .event_store import canonical_hash
from .permissions import require


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class ContextQuery(Strict):
    date_from: date
    date_to: date
    outcome: str | None = Field(default=None, max_length=128)
    limit: int = Field(default=100, ge=1, le=200, strict=True)
    cursor: str | None = Field(default=None, max_length=4096)


class Review(Strict):
    report_id: str = Field(min_length=1, max_length=36)
    revision_id: str = Field(min_length=1, max_length=36)
    input_hash: str = Field(min_length=64, max_length=64)
    text: str = Field(min_length=1, max_length=20000)
    evidence_event_ids: list[str] = Field(default_factory=list, max_length=100)


class Quest(Strict):
    quest_id: str | None = Field(default=None, max_length=36)
    expected_revision: int = Field(default=0, ge=0, strict=True)
    title: str = Field(min_length=1, max_length=200)
    kind: Literal['main', 'side']
    pillar: Literal['business', 'work', 'health', 'learning', 'ca_studies', 'personal']
    start_on: date
    expires_at: datetime
    metric: str = Field(min_length=1, max_length=128)
    unit: str = Field(min_length=1, max_length=40)
    target: float = Field(gt=0, le=1000000, allow_inf_nan=False)
    measurement_source: str = Field(min_length=1, max_length=80)
    source_partition: str | None = Field(default=None, max_length=128)
    state: Literal['active', 'paused', 'completed', 'cancelled'] = 'active'
    evidence_event_ids: list[str] = Field(default_factory=list, max_length=100)


def _events(db, s, identities):
    if len(set(identities)) != len(identities):
        raise ValueError('Evidence IDs must be distinct')
    rows = list(db.scalars(select(Event).where(Event.user_id == s.user_id,
        Event.event_id.in_(identities), Event.privacy_class != 'local_only')))
    from .lifecycle import archived_ids
    if len(rows) != len(identities) or set(identities) & archived_ids(db, s.user_id):
        raise ValueError('Evidence unavailable, archived or excluded')
    return rows


def _quest_rows(db, s):
    return private_rows(db, s, 'quest_record')


def _effective(p, s):
    if p['state'] == 'active' and ensure_aware(datetime.fromisoformat(p['expires_at'])) <= utc_now():
        return 'expired'
    return p['state']


def quest_progress(db, s, p, *, approved_evidence=False):
    end = ensure_aware(datetime.fromisoformat(p['expires_at'])).astimezone(ZoneInfo(s.operational_timezone)).date()
    rows = metric_records(db, s, date.fromisoformat(p['start_on']), end)
    eligible = [r for r in rows if r['is_current'] and r['name'] == p['metric']
        and r['unit'] == p['unit'] and r['measurement_source'] == p['measurement_source']
        and r.get('source_partition') == p.get('source_partition') and type(r['value']) in (int, float)
        and ensure_aware(datetime.fromisoformat(r['observed_at'])) < ensure_aware(datetime.fromisoformat(p['expires_at']))
        and (not approved_evidence or r['event_id'] in p['evidence_event_ids'])]
    value = sum(r['value'] for r in eligible) if eligible else None
    return {'observed': value, 'target': p['target'], 'unit': p['unit'],
        'percent': min(100, max(0, value / p['target'] * 100)) if value is not None else None,
        'evidence_event_ids': sorted({r['event_id'] for r in eligible}),
        'basis': 'sum of current daily observations in one exact metric/source/unit/partition series',
        'unknown_is_zero': False}


def validate(db, s, operation, raw):
    require(db, s, 'note_changes' if operation == 'coaching_review_save' else 'commitment_changes')
    if operation == 'coaching_review_save':
        p = Review.model_validate(raw).model_dump(mode='json')
        report = db.get(ReportPeriod, p['report_id'])
        revision = db.get(ReportRevision, p['revision_id'])
        if not report or report.user_id != s.user_id or not report.published_at or not revision or revision.report_id != report.report_id or revision.input_hash != p['input_hash']:
            raise ValueError('Published report revision unavailable or changed')
        if deterministic_privacy(p['text']).value == 'local_only':
            raise ValueError('Review text excluded from this sync scope')
        _events(db, s, p['evidence_event_ids'])
        return p
    p = Quest.model_validate(raw).model_dump(mode='json')
    expiry = ensure_aware(datetime.fromisoformat(p['expires_at']))
    if datetime.fromisoformat(p['expires_at']).tzinfo is None:
        raise ValueError('Quest expiry requires an explicit timezone')
    start = date.fromisoformat(p['start_on'])
    if expiry <= datetime.combine(start, time(), ZoneInfo(s.operational_timezone)) or (expiry.astimezone(ZoneInfo(s.operational_timezone)).date()-start).days > 31:
        raise ValueError('Quest window must be positive and at most 31 days')
    old = db.get(CoachAction, p['quest_id']) if p['quest_id'] else None
    if p['quest_id'] and (not old or old.user_id != s.user_id or old.action_type != 'quest_record'):
        raise ValueError('Quest unavailable')
    if (old.proposal['revision'] if old else 0) != p['expected_revision']:
        raise ValueError('Quest revision changed; refresh preview')
    if old and body(old, s)['state'] in {'completed', 'cancelled'}:
        raise ValueError('Finished quests are immutable; propose a new quest')
    if p['state'] == 'active':
        if expiry <= utc_now(): raise ValueError('Cannot activate an expired quest')
        existing = [body(r, s) for r in _quest_rows(db, s) if r.action_id != p['quest_id']]
        # Count each local day, not every overlapping quest together: disjoint
        # windows must not consume each other's capacity.
        day = start
        while day <= expiry.astimezone(ZoneInfo(s.operational_timezone)).date():
            midnight = datetime.combine(day, time(), ZoneInfo(s.operational_timezone))
            concurrent = sum(x['kind'] == p['kind'] and _effective(x, s) == 'active'
                and date.fromisoformat(x['start_on']) <= day
                and ensure_aware(datetime.fromisoformat(x['expires_at'])) > midnight for x in existing)
            if midnight < expiry and concurrent >= (1 if p['kind'] == 'main' else 2):
                raise ValueError('Daily limit is one main and two side quests')
            day += timedelta(days=1)
    _events(db, s, p['evidence_event_ids'])
    if p['state'] == 'completed':
        require(db, s, 'explicit_logging')
        if not old or body(old, s)['state'] != 'active' or _effective(body(old, s), s) != 'active':
            raise ValueError('Only an active, unexpired quest can complete')
        previous = body(old, s)
        if any(p[k] != previous[k] for k in p if k not in {'state', 'evidence_event_ids', 'expected_revision', 'quest_id'}):
            raise ValueError('Completion cannot change the accepted target')
        progress = quest_progress(db, s, p, approved_evidence=True)
        if progress['observed'] is None or progress['observed'] < p['target']:
            raise ValueError('Approved current evidence does not meet this target')
    return p


def execute(db, s, operation, raw, source):
    from .owner_lock import lock_owner
    lock_owner(db, s.user_id)
    p = validate(db, s, operation, raw)
    if operation == 'coaching_review_save':
        from .cloud_vault import owner_vault, mutate, Mutation
        v = owner_vault(db, s.user_id, s)
        record = store(db, s, 'coaching_review', 'coaching-review:' + source, p)
        receipt = mutate(db, v.vault_id, 'core-review', Mutation(operation_id=canonical_hash(source),
            kind='create', path='06 Reviews/Assistant/'+p['report_id']+'/'+record.action_id+'.md',
            content=p['text']), s, source='owner_coaching_review')
        record.proposal = {**record.proposal, 'document_id':receipt['document_id']}
        db.flush()
        return {'type': 'coaching_review_saved', 'record_id': record.action_id, 'document': receipt,
            'report_revision_id': p['revision_id'], 'new_xp': 0, 'device_state': 'download_not_verified'}
    row = db.get(CoachAction, p['quest_id']) if p['quest_id'] else None
    row = store(db, s, 'quest_record', 'quest:' + source, p, row)
    return {'type': 'quest_saved', 'quest_id': row.action_id, 'revision': row.proposal['revision'],
        'state': p['state'], 'new_xp': 0, 'message': 'Accepted quest saved. Existing activity XP is not awarded again.'}


def quests(db, s, args):
    require(db, s, 'read_records')
    if set(args)-{'on', 'before', 'limit'}: raise ValueError('Invalid quest query')
    on = date.fromisoformat(args.get('on') or utc_now().astimezone(ZoneInfo(s.operational_timezone)).date().isoformat())
    limit = args.get('limit', 50)
    if type(limit) is not int or not 1 <= limit <= 100: raise ValueError('Invalid page size')
    items = []
    for row in sorted(_quest_rows(db, s), key=lambda r:r.action_id):
        p = body(row, s)
        if args.get('before') and row.action_id <= args['before']: continue
        if not date.fromisoformat(p['start_on']) <= on <= ensure_aware(datetime.fromisoformat(p['expires_at'])).astimezone(ZoneInfo(s.operational_timezone)).date(): continue
        items.append({**p, 'quest_id':row.action_id, 'revision':row.proposal['revision'],
            'state':_effective(p, s), 'progress':quest_progress(db, s, p)})
    xp = gamification(db, s)['lifetime_total']
    page = items[:limit]
    return {'on':str(on), 'quests':page, 'next_cursor':page[-1]['quest_id'] if len(items)>limit else None,
        'level':int(xp//100)+1, 'level_xp':xp%100, 'next_level_xp':100,
        'lifetime_xp':xp, 'daily_limits':{'main':1,'side':2}, 'automatic_acceptance':False,
        'rest_penalty':False, 'extra_quest_xp':False}


def context(db, s, raw):
    require(db, s, 'read_records')
    q = ContextQuery.model_validate(raw)
    if q.date_to < q.date_from or (q.date_to-q.date_from).days > 365:
        raise ValueError('Choose an ordered date range of at most 366 days')
    current = [r for r in metric_records(db, s, q.date_from, q.date_to) if r['is_current']]
    current.sort(key=lambda r:(r['date'], r['metric_id'], r['event_id']))
    query = {'owner':s.user_id, 'from':str(q.date_from), 'to':str(q.date_to), 'outcome':q.outcome}
    fingerprint = canonical_hash({'query':query,'records':current})
    offset = 0
    if q.cursor:
        from .chatgpt_gateway import unpack
        token = unpack(q.cursor, s)
        if token.get('fingerprint') != fingerprint: raise ValueError('Evidence changed; refresh context from the first page')
        offset = token['offset']
        if type(offset) is not int or not 0 <= offset <= len(current): raise ValueError('Invalid cursor')
    from .chatgpt_gateway import pack
    page = current[offset:offset+q.limit]
    groups = defaultdict(list)
    for row in current:
        if type(row['value']) in (int,float):
            groups[(row['name'],row['measurement_source'],row['unit'],row.get('source_partition'))].append(row)
    series = [{'metric':k[0],'source':k[1],'unit':k[2],'partition':k[3],
        'observed_days':len({r['date'] for r in rows}), 'median_observation':median(r['value'] for r in rows),
        'personal_best_observation':max(r['value'] for r in rows), 'interpretation':'descriptive, not automatically better or worse'} for k,rows in sorted(groups.items(),key=lambda x:str(x[0]))]
    from .health_observations import sleep_sessions
    zone = ZoneInfo(s.operational_timezone)
    start = datetime.combine(q.date_from-timedelta(days=1),time(),zone)
    end = datetime.combine(q.date_to+timedelta(days=1),time(),zone)
    sleep = [r for r in sleep_sessions(db,s,start,end) if r['name']=='sleep_duration']
    preceding=[]
    for r in page:
        if q.outcome and r['name']!=q.outcome:continue
        at=ensure_aware(datetime.fromisoformat(r['observed_at']))
        matches=[x for x in sleep if timedelta(0)<=at-ensure_aware(datetime.fromisoformat(x['observed_at']))<=timedelta(hours=24)]
        chosen=max(matches,key=lambda x:x['observed_at'],default=None)
        reported=[x for x in current if x['name']=='sleep_duration' and x['measurement_source'] in {'self_report','telegram','discord','dashboard_command'}
            and timedelta(0)<=at-ensure_aware(datetime.fromisoformat(x['observed_at']))<=timedelta(hours=24)]
        preceding.append({'outcome_event_id':r['event_id'],'outcome_observed_at':r['observed_at'],
            'preceding_measured_sleep':chosen,'preceding_self_reported_sleep':max(reported,key=lambda x:x['observed_at'],default=None),
            'note':'Timestamp association only; not proof of causation. Self-report is separate; Time in Bed excluded.'})
    from .personal_context import read_statements
    reports=list(db.scalars(select(ReportPeriod).where(ReportPeriod.user_id==s.user_id,
        ReportPeriod.period_end>=q.date_from,ReportPeriod.period_start<=q.date_to,ReportPeriod.published_at.is_not(None)).order_by(ReportPeriod.period_end,ReportPeriod.report_id)))
    references=[]
    for report in reports:
        for r in db.scalars(select(ReportRevision).where(ReportRevision.report_id==report.report_id).order_by(ReportRevision.revision_number)):
            references.append({'report_id':report.report_id,'revision_id':r.revision_id,'input_hash':r.input_hash,
                'period_start':str(report.period_start),'period_end':str(report.period_end), 'comparison':r.content.get('comparison',{})})
    report_ids={r.report_id for r in reports}
    reviews=[]
    for row in private_rows(db,s,'coaching_review'):
        p=body(row,s)
        if p['report_id'] in report_ids:
            reviews.append({'record_id':row.action_id,'report_id':p['report_id'],'revision_id':p['revision_id'],
                'document_id':row.proposal.get('document_id'),'reader':'vault_document_read'})
    from ..models import DailyPulse
    from .pulse_state import fold_pulses
    pulses=defaultdict(list)
    for row in db.scalars(select(DailyPulse).where(DailyPulse.user_id==s.user_id,
            DailyPulse.operational_date.between(q.date_from,q.date_to))):pulses[row.operational_date].append(row)
    ratings=[]
    for day,rows in sorted(pulses.items()):
        effective=fold_pulses(rows)
        ratings.append({'on':str(day),**{k:getattr(effective,k) for k in ('mood','energy','stress')},
            'source_ids':effective.field_sources,'observed_at':{k:v.isoformat() for k,v in effective.field_observed_at.items()}})
    journal_refs=[]
    for row in private_rows(db,s,'journal_record'):
        p=body(row,s)
        if str(q.date_from)<=p['on']<=str(q.date_to):
            journal_refs.append({'journal_id':row.action_id,'on':p['on'],'components':list(p['documents'])})
    circumstances=read_statements(db,s,q.date_from,q.date_to,private_authorized=True)
    return {'period':query,'evidence_fingerprint':fingerprint,'metrics':page,'series':series,
        'next_cursor':pack({'fingerprint':fingerprint,'offset':offset+len(page)},s) if offset+len(page)<len(current) else None,
        'total_metric_records':len(current),'coverage':{'observed_metric_days':len({r['date'] for r in current}),'requested_days':(q.date_to-q.date_from).days+1},
        'freshness':{'latest_metric_received_at':max((r['received_at'] for r in current),default=None)},
        'preceding_sleep':preceding,'published_reports':references,'approved_review_documents':reviews,
        'ratings':ratings,'journal_references':journal_refs,
        'focus_observations':focus_context(db,s,q),
        'context':circumstances,'context_limits':{'maximum_statements':40,'maximum_characters_per_statement':2000,
            'possibly_truncated':len(circumstances.get('statements',[]))>=40 or any(len(x['text'])>=2000 for x in circumstances.get('statements',[])),
            'missing_is_absent':False},
        'related_reads':{'journals':'journal_list then journal_read for exact components',
            'digital_activity':'digital_domain_audit; follow every returned cursor, use measured foreground fields only',
            'finance':'finance, explicitly requested relevant currency only', 'ratings':'get_metric_history and effective Daily Pulse',
            'commitments':'query_commitments, distinguish planned from completed'},
        'rules':['Facts, hypotheses, counterevidence and unknowns must be separate.',
            'Keep dials, connections, meetings, sales and available work time distinct. Do not infer intent from switching.',
            'Compare only equal windows, units and source series. No causal percentages or diagnoses.',
            'No measured sleep is unknown, not proof of good or poor sleep. No records is not zero.',
            'Suggestions are not accepted quests. Save a review only after exact approval.']}


def focus_context(db,s,q):
    """Describe existing minimized foreground observations; never infer purpose."""
    if (q.date_to-q.date_from).days>30:
        return {'state':'narrow_to_31_days','reason':'No partial activity window was silently substituted'}
    from . import digital_domain_audit as audit
    from . import digital_activity as digital
    query=audit.Query(date_from=q.date_from,date_to=q.date_to)
    now=utc_now()
    devices,raw,coverage,start,end=audit.observed(db,s,query,now,now)
    p=digital.policy(db,s)
    totals=defaultdict(int);switches=returns=segments=0;longest=0
    for device in devices:
        previous=None;seen=set();block=0
        for left,right,seg,keys,conflict in audit.disjoint(raw[device.action_id]):
            state='unknown' if conflict else 'excluded' if digital.excluded(seg,p) else seg['state']
            totals[state]+=max(0,right-left)
            if conflict or state!='active':previous=None;block=0;continue
            identity=(seg['app'],seg.get('domain') if p['share_domains'] and digital.domain_foreground_compatible(seg) else '')
            segments+=1
            contiguous=previous is not None and 0<=left-previous[1]<=1000000
            if contiguous and identity!=previous[0]:switches+=1
            if previous is None or identity!=previous[0] or not contiguous:
                if identity in seen:returns+=1
                seen.add(identity);block=right-left
            else:block+=right-left
            longest=max(longest,block);previous=(identity,right)
    return {'state':'observed' if segments else 'unknown_or_no_permitted_active_evidence',
        'active_segments':segments,'adjacent_foreground_switches':switches,'estimated_returns':returns,
        'longest_same_app_domain_block_seconds':longest/1000000 if segments else None,
        'states_seconds':{k:v/1000000 for k,v in totals.items()},
        'source_coverage':coverage,'device_count':len(devices),
        'rules':['Overlap-resolved foreground evidence only; idle, excluded and conflicting intervals break a block.',
            'Adjacency permits at most a one-second collection gap. Returns are observed revisits, not deliberate distractions.',
            'Multiple devices are gross device time, not unique human attention. Untracked time remains unknown.',
            'No new monitoring, raw URLs, titles, browsing content, diagnosis or inferred intention.']}
