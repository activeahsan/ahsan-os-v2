"""Complete read-only domain inventory over existing encrypted minimized batches.

No collection, external classification, event writes or XP. Integer microseconds
are authoritative. Sessions describe evidence gaps, never intention or diagnosis.
"""
import base64
from collections import defaultdict
from datetime import date,datetime,time,timedelta,timezone
from decimal import Decimal
from zoneinfo import ZoneInfo
from pydantic import Field
from sqlalchemy import select
from ..models import CoachAction,utc_now
from ..operational_time import ensure_aware
from . import digital_activity as d
from .conversation_history import encrypt_history,decrypt_history
from .event_store import canonical_hash
from .permissions import require

ZONE=ZoneInfo('Asia/Karachi')
EPOCH=datetime(1970,1,1,tzinfo=timezone.utc)
class Query(d.Strict):
    date_from:date
    date_to:date
    device_id:str|None=Field(default=None,max_length=128)
    domain:str|None=Field(default=None,min_length=1,max_length=253)
    category:str|None=Field(default=None,min_length=1,max_length=80)
    policy_revision:int|None=Field(default=None,strict=True,ge=0)
    session_gap_minutes:int=Field(default=5,strict=True,ge=1,le=120)
    limit:int=Field(default=50,strict=True,ge=1,le=200)
    cursor:str|None=Field(default=None,max_length=4096)

def us(delta):return (delta.days*86400+delta.seconds)*1000000+delta.microseconds
def stamp(value):return us(ensure_aware(value).astimezone(timezone.utc)-EPOCH)
def iso(value):return (EPOCH+timedelta(microseconds=value)).astimezone(ZONE).isoformat()
def seconds(value):return format(Decimal(value)/1000000,'f')
def split_days(a,b):
    while a<b:
        on=(EPOCH+timedelta(microseconds=a)).astimezone(ZONE).date()
        end=min(b,stamp(datetime.combine(on+timedelta(days=1),time.min,ZONE)))
        yield str(on),a,end
        a=end

def observed(session,s,q,watermark,now):
    """Stream all owner batch metadata, decrypt only intersecting eligible batches.

    Unlike dashboard reads there is no 10,000-row, top-15 or timeline cutoff.
    """
    devices=list(session.scalars(select(CoachAction).where(CoachAction.user_id==s.user_id,
        CoachAction.action_type=='digital_device').order_by(CoachAction.action_id)))
    devices=[r for r in devices if not q.device_id or r.action_id==q.device_id]
    if q.device_id and not devices:raise ValueError('Device unavailable')
    selected={r.action_id for r in devices}
    a=stamp(datetime.combine(q.date_from,time.min,ZONE))
    b=min(stamp(datetime.combine(q.date_to+timedelta(days=1),time.min,ZONE)),stamp(now))
    raw=defaultdict(list);fingerprints=[];batch_count=segment_count=0
    browser_batches=imported=0
    query=select(CoachAction).where(CoachAction.user_id==s.user_id,
        CoachAction.action_type=='digital_batch',CoachAction.created_at<=watermark).order_by(CoachAction.action_id)
    for row in session.scalars(query.execution_options(yield_per=100)):
        meta=row.proposal;device=meta.get('device_id')
        if device not in selected:continue
        if stamp(datetime.fromisoformat(meta['end']))<=a or stamp(datetime.fromisoformat(meta['start']))>=b:continue
        if row.status!='completed':raise ValueError('Incomplete retained evidence; cannot claim complete audit')
        payload=d.unpack(meta['ciphertext'],s)
        fingerprints.append((row.action_id,canonical_hash(meta)))
        batch_count+=1;browser_batches+=bool(payload.get('browser_available'))
        imported+=payload.get('acquisition')=='owner_approved_import'
        for seg in payload['segments']:
            x=max(a,stamp(datetime.fromisoformat(seg['start'])));y=min(b,stamp(datetime.fromisoformat(seg['end'])))
            if x>=y:continue
            segment_count+=1
            original=(stamp(datetime.fromisoformat(seg['start'])),stamp(datetime.fromisoformat(seg['end'])),
                seg['state'],seg['app'],seg['domain'])
            raw[device].append((x,y,seg,original))
    return devices,raw,{'retained_batches':batch_count,'retained_segments':segment_count,
        'batches_with_browser_bucket_available':browser_batches,'owner_approved_import_batches':imported,
        'evidence_fingerprint':canonical_hash(fingerprints)},a,b

def disjoint(rows):
    """Union duplicates within a PC. Conflicting overlaps remain unattributed.

    PCs remain independent sources (gross device time), never unique attention.
    """
    unique={};events=defaultdict(list)
    for x,y,seg,key in rows:unique[(x,y,key)]=(seg,key)
    for index,((x,y,_),(seg,key)) in enumerate(unique.items()):
        events[x].append((True,index,seg,key));events[y].append((False,index,seg,key))
    active={};previous=None
    for at in sorted(events):
        if previous is not None and previous<at and active:
            values=list(active.values());signatures={(v[0]['state'],v[0]['app'],v[0]['domain']) for v in values}
            if len(signatures)==1:yield previous,at,values[0][0],{v[1] for v in values},False
            else:yield previous,at,{'state':'unknown','app':'','domain':''},set(),True
        for add,index,seg,key in events[at]:
            if add:active[index]=(seg,key)
            else:active.pop(index,None)
        previous=at

def sessions(intervals,gap):
    result=0;end=None
    for a,b in sorted(intervals):
        if end is None or a-end>gap:result+=1
        end=max(b,end or b)
    return result

def read(session,s,args):
    require(session,s,'read_records')
    q=Query.model_validate(args)
    if not 0<=(q.date_to-q.date_from).days<=30:raise ValueError('At most 31 exact local dates')
    if q.date_to==date.max:raise ValueError('Date range requires a following-day boundary')
    if q.domain:d.Segment.clean_domain(q.domain)
    p=d.policy(session,s)
    if q.policy_revision is not None and q.policy_revision!=p['revision']:raise ValueError('Policy revision changed')
    if q.category is not None and q.category not in p['categories']:raise ValueError('Unknown owner category')
    now=ensure_aware(utc_now());watermark=now;after='';expires=now+timedelta(minutes=30)
    scope={k:v for k,v in q.model_dump(mode='json').items() if k not in {'cursor','limit'}}
    query_hash=canonical_hash({'owner':s.user_id,'query':scope,'policy':p})
    token=None
    if q.cursor:
        try:
            token=__import__('json').loads(decrypt_history(base64.urlsafe_b64decode(q.cursor),s,purpose='digital_domain_audit_cursor'))
            if token['query']!=query_hash or datetime.fromisoformat(token['expires'])<=now:raise ValueError()
            watermark=datetime.fromisoformat(token['watermark']);expires=datetime.fromisoformat(token['expires']);after=token['after']
            now=datetime.fromisoformat(token['observed_at'])
        except Exception:raise ValueError('Invalid, changed or expired audit cursor') from None
    ds,raw,coverage,a,b=observed(session,s,q,watermark,now)
    snapshot=canonical_hash({'evidence':coverage['evidence_fingerprint'],'devices':[(r.action_id,r.status,r.proposal.get('revision')) for r in ds]})
    if token and token['snapshot']!=snapshot:raise ValueError('Evidence changed; restart audit')
    domains={};daily_coverage={};gap=q.session_gap_minutes*60*1000000
    for device in ds:
        for on,x,y in split_days(a,max(a,b)):
            daily_coverage[(device.action_id,on)]={'device_id':device.action_id,'on':on,
                'requested_elapsed_microseconds':y-x,'retained_microseconds':0,
                'states_microseconds':{state:0 for state in d.STATES},'conflicting_overlap_microseconds':0}
        for x,y,seg,keys,conflict in disjoint(raw[device.action_id]):
            privacy=d.excluded(seg,p) or seg['state']=='excluded'
            state='excluded' if privacy else seg['state']
            name=seg['domain'] if p['share_domains'] and not privacy and state in {'active','input_idle','passive_media'} else ''
            category=d.classify(seg,p) if name else None
            rule=d.classification_rule(seg,p) if name else None
            basis='approved_domain_rule' if rule and rule['domain'] else 'application_rule_only_domain_unclassified' if rule else 'unclassified'
            for on,left,right in split_days(x,y):
                cov=daily_coverage[(device.action_id,on)];n=right-left
                cov['retained_microseconds']+=n;cov['states_microseconds'][state]+=n
                if conflict:cov['conflicting_overlap_microseconds']+=n
                if not name:continue
                if q.category and category!=q.category:continue
                # Validate retained domain before returning anything, even legacy evidence.
                d.Segment.clean_domain(name)
                row=domains.setdefault(name,{'domain':name,'_categories':set(),'_bases':set(),'_keys':set(),'_intervals':defaultdict(list),
                    '_compatible_keys':set(),'_compatible_intervals':defaultdict(list),'_compatible_states':{v:0 for v in ('active','input_idle','passive_media')},
                    '_daily':{},'_apps':set(),'first':left,'last':right,'states_microseconds':{v:0 for v in ('active','input_idle','passive_media')}})
                row['_categories'].add(category);row['_keys'].update((device.action_id,*k) for k in keys)
                row['_bases'].add(basis)
                row['_intervals'][device.action_id].append((left,right));row['_apps'].add(seg['app'])
                row['first']=min(row['first'],left);row['last']=max(row['last'],right);row['states_microseconds'][state]+=n
                day=row['_daily'].setdefault(on,{'on':on,'states_microseconds':{v:0 for v in ('active','input_idle','passive_media')},'_keys':set(),'_intervals':defaultdict(list)})
                day['states_microseconds'][state]+=n;day['_keys'].update((device.action_id,*k) for k in keys);day['_intervals'][device.action_id].append((left,right))
                if d.domain_foreground_compatible(seg):
                    row['_compatible_keys'].update((device.action_id,*k) for k in keys)
                    row['_compatible_intervals'][device.action_id].append((left,right));row['_compatible_states'][state]+=n
                    day.setdefault('_compatible_states',{v:0 for v in ('active','input_idle','passive_media')})[state]+=n
                    day.setdefault('_compatible_intervals',defaultdict(list))[device.action_id].append((left,right))
    result=[]
    for name,row in sorted(domains.items()):
        if q.domain and not d.domain_matches(name,q.domain):continue
        # With application-qualified rules a domain may have multiple approved labels.
        if q.category and q.category not in row['_categories']:continue
        states=row['states_microseconds'];total=sum(states.values());compatible=sum(row['_compatible_states'].values());daily=[]
        for on,day in sorted(row['_daily'].items()):
            count=sum(sessions(v,gap) for v in day.get('_compatible_intervals',{}).values())
            measured=sum(day.get('_compatible_states',{}).values());tagged=sum(day['states_microseconds'].values())
            daily.append({'on':on,'measured_microseconds':measured,'measured_seconds':seconds(measured),
                'recorded_tag_microseconds':tagged,'recorded_tag_seconds':seconds(tagged),
                'states_microseconds':day.get('_compatible_states',{v:0 for v in states}),
                'recorded_tag_states_microseconds':day['states_microseconds'],'observed_segment_count':len(day['_keys']),
                'estimated_sessions':count,'estimated_returns':sum(max(0,sessions(v,gap)-1) for v in day.get('_compatible_intervals',{}).values()),
                'recorded_tag_estimated_sessions':sum(sessions(v,gap) for v in day['_intervals'].values()),
                'recorded_tag_estimated_returns':sum(max(0,sessions(v,gap)-1) for v in day['_intervals'].values())})
        result.append({'domain':name,'categories':sorted(row['_categories']),
            'classification_basis':'approved_owner_rule' if row['_categories']!={'Other / Unclassified'} else 'unclassified',
            'domain_classification_basis':sorted(row['_bases']),
            'measured_microseconds':compatible,'measured_seconds':seconds(compatible),'states_microseconds':row['_compatible_states'],
            'recorded_tag_microseconds':total,'recorded_tag_seconds':seconds(total),'recorded_tag_states_microseconds':states,
            'unverified_domain_tag_microseconds':total-compatible,
            'attribution':'browser_compatible' if compatible==total else 'unverified_nonbrowser_only' if not compatible else 'mixed_browser_and_unverified',
            'unknown_domain_attribution':None,'observed_segment_count':len(row['_keys']),
            'foreground_compatible_segment_count':len(row['_compatible_keys']),
            'estimated_sessions':sum(sessions(v,gap) for v in row['_compatible_intervals'].values()),
            'recorded_tag_estimated_sessions':sum(sessions(v,gap) for v in row['_intervals'].values()),
            'recorded_tag_estimated_daily_returns':sum(v['recorded_tag_estimated_returns'] for v in daily),
            'estimated_daily_returns':sum(v['estimated_returns'] for v in daily),
            'earliest_observed_at':iso(row['first']),'latest_observed_end_at':iso(row['last']),
            'foreground_application_evidence':sorted(v for v in row['_apps'] if v),
            'earliest_browser_compatible_at':iso(min(a for intervals in row['_compatible_intervals'].values() for a,_ in intervals)) if compatible else None,
            'latest_browser_compatible_end_at':iso(max(b for intervals in row['_compatible_intervals'].values() for _,b in intervals)) if compatible else None,
            'daily':daily})
    available=[r for r in result if r['domain']>after];page=available[:q.limit];cursor=None
    if len(available)>q.limit:
        import json
        cursor=base64.urlsafe_b64encode(encrypt_history(json.dumps({'query':query_hash,'watermark':watermark.isoformat(),
            'observed_at':now.isoformat(),'expires':expires.isoformat(),'after':page[-1]['domain'],'snapshot':snapshot}).encode(),s,purpose='digital_domain_audit_cursor')).decode()
    for cov in daily_coverage.values():
        cov['untracked_microseconds']=max(0,cov['requested_elapsed_microseconds']-cov['retained_microseconds'])
    return {'timezone':'Asia/Karachi','period':{'start':str(q.date_from),'end':str(q.date_to)},
        'policy_revision':p['revision'],'policy_fingerprint':canonical_hash(p),'watermark':watermark.isoformat(),
        'domains':page,'total_matching_domains':len(result),'next_cursor':cursor,'complete_retained_evidence':True,
        'total_matching_microseconds':sum(r['measured_microseconds'] for r in result),
        'total_matching_seconds':seconds(sum(r['measured_microseconds'] for r in result)),
        'total_recorded_tag_microseconds':sum(r['recorded_tag_microseconds'] for r in result),
        'total_recorded_tag_seconds':seconds(sum(r['recorded_tag_microseconds'] for r in result)),
        'measurement_scope':'measured fields count browser-foreground-compatible evidence only; recorded_tag fields preserve unverified legacy tags separately. Zero compatible evidence does not establish zero actual browsing.',
        'coverage':{**coverage,'daily':list(daily_coverage.values()),'historical_browser_instrumentation_complete':None,
            'domain_observation_status':'observed' if domains else 'unknown_or_no_permitted_domain_evidence'},
        'devices':[{'device_id':r.action_id,'last_upload_at':r.proposal.get('last_upload_at'),
            'last_seen_at':r.proposal.get('last_seen_at'),'last_interval_end':r.proposal.get('last_interval_end'),
            'fresh':bool(r.proposal.get('last_seen_at') and ensure_aware(datetime.fromisoformat(r.proposal['last_seen_at']))>ensure_aware(utc_now())-timedelta(minutes=15))} for r in ds],
        'session_rule':{'inactivity_gap_minutes':q.session_gap_minutes,'scope':'per domain and PC; daily returns reset each local day; sessions across query edges are censored estimates'},
        'limitations':['Complete means all retained permitted Core batches, not complete browser history.',
            'Collector merges adjacent same-app/domain/state observations; source browser event IDs, URLs, titles, tab IDs and redirects are not retained.',
            'Legacy domain tags on non-browser foreground applications are not verified visits and are excluded from measured foreground totals/session estimates; their source tags remain readable separately.',
            'Unknown/excluded/private/uninstrumented intervals cannot be attributed to a domain or reconstructed.',
            'Observed segments and gap-based sessions do not establish deliberate visits, sexual behavior, attention or addiction.',
            'Categories are owner-approved labels, not external site verification. Unfamiliar domains remain unclassified; no adult-site list or external lookup is used.',
            'Different PCs are gross device time; overlapping devices are not unique human screen time.']}
