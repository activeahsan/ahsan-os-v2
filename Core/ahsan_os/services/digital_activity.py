"""OS-012: encrypted, scoped device summaries. No activity events, XP or raw URLs."""
import hashlib,hmac,re,secrets
from collections import defaultdict
from datetime import date,datetime,time,timedelta,timezone
from zoneinfo import ZoneInfo
from typing import Literal
from pydantic import BaseModel,ConfigDict,Field,field_validator,model_validator
from sqlalchemy import select
from ..models import CoachAction,utc_now
from ..operational_time import ensure_aware
from .owner_lock import lock_owner
from .permissions import require
from .event_store import canonical_hash

CATEGORIES=['CA Studies','Work / Ahsan OS Development','Business','Reading / Learning',
    'Entertainment / Gaming','Social Media / Distractions','Other / Unclassified']
STATES=['active','input_idle','passive_media','locked','unknown','excluded','unavailable']
class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid')
class Rule(Strict):
    app:str=Field(default='',max_length=100)
    domain:str=Field(default='',max_length=253)
    category:str=Field(min_length=1,max_length=80)
class Policy(Strict):
    revision:int=Field(ge=0,strict=True)
    categories:list[str]=Field(default_factory=lambda:list(CATEGORIES),min_length=1,max_length=20)
    rules:list[Rule]=Field(default_factory=list,max_length=100)
    exclude_apps:list[str]=Field(default_factory=lambda:['keepass.exe','bitwarden.exe','1password.exe'],max_length=100)
    exclude_domains:list[str]=Field(default_factory=list,max_length=100)
    watch_domains:list[str]=Field(default_factory=list,max_length=100)
    share_domains:bool=Field(default=True,strict=True)
    idle_threshold_seconds:int=Field(default=180,ge=60,le=1800,strict=True)
class Segment(Strict):
    start:datetime
    end:datetime
    state:Literal['active','input_idle','passive_media','locked','unknown','excluded','unavailable']
    app:str=Field(default='',max_length=100)
    domain:str=Field(default='',max_length=253)
    changes:int=Field(default=0,ge=0,le=10000,strict=True)
    @field_validator('app')
    @classmethod
    def clean_app(cls,v):
        if v and not re.fullmatch(r'[\w .+()@-]{1,96}\.exe',v,re.I):raise ValueError('Windows executable basename only')
        return v
    @field_validator('domain')
    @classmethod
    def clean_domain(cls,v):
        if v and (not re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}',v) or len(v)>253):raise ValueError('Public domain only, no URL/path/title')
        return v
class Batch(Strict):
    start:datetime
    end:datetime
    policy_revision:int=Field(ge=0,strict=True)
    segments:list[Segment]=Field(min_length=1,max_length=500)
    source:Literal['activitywatch']='activitywatch'
    bridge_version:Literal['1']='1'
    browser_available:bool=False
    acquisition:Literal['live','owner_approved_import']='live'
    @model_validator(mode='after')
    def bounded(self):
        if self.start.tzinfo is None or self.end.tzinfo is None:raise ValueError('Offsets required')
        seconds=(self.end-self.start).total_seconds()
        if not 0<seconds<=300:raise ValueError('At most five minutes per immutable batch')
        if self.start.timestamp()%300 or seconds!=300:raise ValueError('Aligned five-minute intervals required')
        cursor=self.start
        for s in self.segments:
            if s.start.tzinfo is None or s.end.tzinfo is None or s.start!=cursor or not s.start<s.end or s.end>self.end:raise ValueError('Contiguous nonoverlapping coverage required')
            cursor=s.end
        if cursor!=self.end:raise ValueError('Missing coverage must be explicit unknown')
        if self.end>utc_now()+timedelta(minutes=1) or self.start<utc_now()-timedelta(days=31):raise ValueError('Outside bounded ingest window')
        return self

def pack(v,s):
    from .chatgpt_gateway import pack as p
    return p(v,s)
def unpack(v,s):
    from .chatgpt_gateway import unpack as p
    return p(v,s)
def policy(session,s):
    from ..models import Profile
    p=session.get(Profile,s.user_id)
    raw=(p.profile_data or {}).get('digital_policy') if p else None
    return Policy.model_validate(unpack(raw,s) if raw else {'revision':0}).model_dump(mode='json')
def validate_policy(raw):
    p=Policy.model_validate(raw).model_dump(mode='json')
    if len(set(p['categories']))!=len(p['categories']) or 'Other / Unclassified' not in p['categories']:raise ValueError('Unique categories including Other / Unclassified required')
    for r in p['rules']:
        if not(r['app'] or r['domain']) or r['category'] not in p['categories']:raise ValueError('Rule needs a source and an allowed category')
        Segment.clean_app(r['app']);Segment.clean_domain(r['domain'])
    for a in p['exclude_apps']:Segment.clean_app(a)
    for d in p['exclude_domains']:Segment.clean_domain(d)
    for d in p['watch_domains']:Segment.clean_domain(d)
    return p
def devices(session,s):
    return list(session.scalars(select(CoachAction).where(CoachAction.user_id==s.user_id,CoachAction.action_type=='digital_device').order_by(CoachAction.created_at.desc()).limit(100)))
def owned_device(session,s,identity):
    row=session.get(CoachAction,identity,populate_existing=True)
    if not row or row.user_id!=s.user_id or row.action_type!='digital_device':raise ValueError('Device unavailable')
    return row
def validate(session,s,op,p):
    require(session,s,'explicit_logging')
    if op=='digital_enroll':
        if set(p)!={'label','own_windows_user_consent'} or p['own_windows_user_consent'] is not True or not isinstance(p['label'],str) or not 1<=len(p['label'])<=80:raise ValueError('Own-user consent and device label required')
        if sum(d.status!='revoked' for d in devices(session,s))>=10:raise ValueError('Active device limit reached; revoke unused devices')
    elif op=='digital_policy':
        p=validate_policy(p)
        if p['revision']!=policy(session,s)['revision']:raise ValueError('Policy changed; refresh')
    elif op=='digital_device':
        if set(p)!={'device_id','revision','state'} or p['state'] not in {'active','paused','revoked'}:raise ValueError('Invalid device control')
        row=owned_device(session,s,p['device_id'])
        if row.proposal['revision']!=p['revision'] or row.status=='revoked':raise ValueError('Device changed or revoked')
    else:raise ValueError('Unknown digital operation')
    return p
def execute(session,s,op,p,source):
    profile=lock_owner(session,s.user_id);p=validate(session,s,op,p)
    if op=='digital_enroll':
        secret=secrets.token_urlsafe(32)
        row=CoachAction(user_id=s.user_id,action_type='digital_device',status='active',idempotency_key='digital-device:'+source,
            proposal={'revision':1,'token_hash':hashlib.sha256(secret.encode()).hexdigest(),
                'ciphertext':pack({'label':p['label'],'consent_scope':'own Windows user, executable names and domain-only evidence; no titles/URLs'},s)})
        session.add(row);session.flush()
        return {'type':op,'state':'registered_not_connected','device_id':row.action_id,'revision':1,
            'pairing_token':'aosda.'+row.action_id+'.'+secret,'api_base':s.public_base_url.rstrip('/'),
            'notice':'Sensitive collector-only credential. Paste into Windows setup, never a command argument. No data collected yet. No XP.'}
    if op=='digital_policy':
        old=policy(session,s);p={**p,'revision':old['revision']+1}
        session.add(CoachAction(user_id=s.user_id,action_type='digital_policy_history',status='retained',
            idempotency_key='digital-policy:'+source,proposal={'ciphertext':pack(old,s)}))
        profile.profile_data={**profile.profile_data,'digital_policy':pack(p,s)}
        return {'type':op,'state':'canonical_saved','policy':p,'notice':'Classification changes re-read minimized source evidence; collector must refresh privacy settings before next upload. No XP.'}
    row=owned_device(session,s,p['device_id']);row.status=p['state'];row.proposal={**row.proposal,'revision':row.proposal['revision']+1}
    return {'type':op,'state':row.status,'device_id':row.action_id,'revision':row.proposal['revision'],'new_xp':0}

def authenticate(session,s,token):
    try:
        prefix,identity,secret=token.split('.')
        if prefix!='aosda' or len(secret)>100:raise ValueError()
        row=owned_device(session,s,identity)
        if row.status=='revoked' or not hmac.compare_digest(row.proposal['token_hash'],hashlib.sha256(secret.encode()).hexdigest()):raise ValueError()
        return row
    except (ValueError,AttributeError,TypeError):raise PermissionError('Invalid collector credential') from None
def device_config(session,s,row):
    from .permissions import policy as permissions
    return {'device_id':row.action_id,'state':row.status if permissions(session,s).explicit_logging else 'paused','policy':policy(session,s),'timezone':'Asia/Karachi',
        'max_history_days':31,'raw_urls_and_titles_allowed':False,
        'sync_request':row.proposal.get('sync_request')}

def request_sync(session,s,identity):
    """Bounded collection nudge, not permission to resume or change a policy."""
    require(session,s,'explicit_logging');lock_owner(session,s.user_id)
    row=owned_device(session,s,identity)
    if row.status!='active':raise ValueError('Only an active collector may sync')
    now=utc_now();prior=row.proposal.get('sync_request')
    if prior and now-ensure_aware(datetime.fromisoformat(prior['requested_at']))<timedelta(seconds=60):
        return {'device_id':identity,**prior}
    value={'request_id':secrets.token_hex(16),'requested_at':now.isoformat(),'state':'requested'}
    row.proposal={**row.proposal,'sync_request':value}
    return {'device_id':identity,**value}

def sync_result(session,s,row,p):
    if set(p)!={'request_id','state'} or p['state'] not in {'uploaded','caught_up','needs_attention','paused'}:raise ValueError('Invalid sync result')
    lock_owner(session,s.user_id);row=owned_device(session,s,row.action_id)
    prior=row.proposal.get('sync_request')
    if not prior or prior['request_id']!=p['request_id']:raise ValueError('Sync request changed')
    if prior['state']=='requested':
        row.proposal={**row.proposal,'sync_request':{**prior,'state':p['state'],'finished_at':utc_now().isoformat(),
            'interval_through':row.proposal.get('last_interval_end')}}
    return {'state':'acknowledged'}
def domain_matches(d,rule):return bool(rule) and (d==rule or d.endswith('.'+rule))

def domain_foreground_compatible(seg):
    # Legacy bridge could attach the last web observation to a non-browser app.
    # Preserve that source tag, but never count it as known foreground browsing.
    return seg['app'].lower() in {'chrome.exe','msedge.exe','firefox.exe','brave.exe','opera.exe','vivaldi.exe'}
def excluded(seg,p):return seg['app'].lower() in [a.lower() for a in p['exclude_apps']] or any(domain_matches(seg['domain'],d) for d in p['exclude_domains'])
def classification_rule(seg,p):
    # A permitted domain is more specific than its generic browser executable.
    # More-specific suffixes win; original order breaks equal-specificity ties.
    rules=sorted(enumerate(p['rules']),key=lambda item:(-bool(item[1]['domain']),-len(item[1]['domain']),-bool(item[1]['app']),item[0]))
    for _,r in rules:
        if (not r['app'] or seg['app'].lower()==r['app'].lower()) and (not r['domain'] or domain_matches(seg['domain'],r['domain'])):return r
    return None

def classify(seg,p):
    rule=classification_rule(seg,p)
    return rule['category'] if rule else 'Other / Unclassified'
def ingest(session,s,row,raw):
    lock_owner(session,s.user_id);require(session,s,'explicit_logging')
    row=owned_device(session,s,row.action_id)
    if row.status!='active':raise PermissionError('Collector paused or revoked')
    value=Batch.model_validate(raw);p=policy(session,s)
    if value.policy_revision!=p['revision']:raise ValueError('policy_refresh_required')
    data=value.model_dump(mode='json')
    for seg in data['segments']:
        if excluded(seg,p) or (not p['share_domains'] and seg['domain']):raise ValueError('Excluded evidence; refresh and minimize locally')
        if seg['state'] in {'unknown','excluded','unavailable','locked'} and (seg['app'] or seg['domain']):raise ValueError('Unavailable/private states cannot carry app/domain')
    key='digital:'+row.action_id+':'+str(int(value.start.timestamp()))
    digest=canonical_hash(raw)
    existing=session.scalar(select(CoachAction).where(CoachAction.user_id==s.user_id,CoachAction.idempotency_key==key))
    if existing:
        if existing.proposal['fingerprint']!=digest:raise ValueError('Immutable interval conflict; retained original, not overwritten')
        return {'state':'already_stored','batch_id':existing.action_id,'new_xp':0}
    if session.scalar(select(CoachAction).where(CoachAction.user_id==s.user_id,CoachAction.idempotency_key=='digital-receipt:'+key)):
        raise ValueError('Duplicate device interval')
    item=CoachAction(user_id=s.user_id,action_type='digital_batch',status='completed',idempotency_key=key,
        proposal={'device_id':row.action_id,'start':value.start.isoformat(),'end':value.end.isoformat(),
            'fingerprint':digest,'ciphertext':pack(data,s)})
    session.add(item);session.flush()
    row.proposal={**row.proposal,'last_upload_at':utc_now().isoformat(),'last_interval_end':value.end.isoformat(),
        'bridge_version':value.bridge_version,'browser_available':value.browser_available}
    return {'state':'stored_encrypted','batch_id':item.action_id,'new_xp':0}

def read(session,s,args):
    require(session,s,'read_records')
    if set(args)-{'date_from','date_to','device_id'}:raise ValueError('Invalid digital query')
    today=utc_now().astimezone(ZoneInfo('Asia/Karachi')).date()
    end=date.fromisoformat(args.get('date_to') or str(today));start=date.fromisoformat(args.get('date_from') or str(end-timedelta(days=6)))
    if not 0<=(end-start).days<=30:raise ValueError('At most 31 days')
    zone=ZoneInfo('Asia/Karachi');a=datetime.combine(start,time.min,zone);b=datetime.combine(end+timedelta(days=1),time.min,zone)
    p=policy(session,s);ds=devices(session,s);selected=[d for d in ds if not args.get('device_id') or args['device_id']==d.action_id]
    if args.get('device_id') and not selected:raise ValueError('Device unavailable')
    selected_ids={d.action_id for d in selected}
    query=select(CoachAction).where(CoachAction.user_id==s.user_id,CoachAction.action_type=='digital_batch',
        CoachAction.created_at>=a.astimezone(timezone.utc)-timedelta(days=32)).order_by(CoachAction.created_at.desc()).limit(10001)
    batches=list(session.scalars(query));truncated=len(batches)>10000
    daily={};apps=defaultdict(float);domains=defaultdict(float);cats=defaultdict(lambda:defaultdict(float));timeline=[]
    hourly={};watch=defaultdict(float)
    coverage_start={d.action_id:ensure_aware(d.created_at) for d in selected}
    for row in batches[:10000]:
        if row.proposal['device_id'] not in selected_ids:continue
        payload=unpack(row.proposal['ciphertext'],s)
        coverage_start[row.proposal['device_id']]=min(coverage_start[row.proposal['device_id']],datetime.fromisoformat(payload['start']))
        for seg in payload['segments']:
            x=max(datetime.fromisoformat(seg['start']),a);stop=min(datetime.fromisoformat(seg['end']),b,utc_now())
            while x<stop:
                on=x.astimezone(zone).date();y=min(stop,datetime.combine(on+timedelta(days=1),time.min,zone));n=(y-x).total_seconds()
                key=(row.proposal['device_id'],str(on));d=daily.setdefault(key,{'device_id':key[0],'on':key[1],**{k:0 for k in STATES},'captured_seconds':0})
                privacy_excluded=excluded(seg,p);state='excluded' if privacy_excluded else seg['state'];d[state]+=n;d['captured_seconds']+=n
                compatible=domain_foreground_compatible(seg)
                category=classify(seg if compatible else {**seg,'domain':''},p) if not privacy_excluded else 'Other / Unclassified'
                if state in {'active','input_idle','passive_media'}:
                    if seg['app']:apps[seg['app']]+=n
                    if p['share_domains'] and seg['domain'] and compatible:domains[seg['domain']]+=n
                    cats[category]['seconds']+=n;cats[category][state+'_seconds']+=n
                    if p['share_domains'] and seg['domain'] and compatible and any(domain_matches(seg['domain'],v) for v in p['watch_domains']):watch[seg['domain']]+=n
                hx=x
                while hx<y:
                    hour=hx.astimezone(zone).replace(minute=0,second=0,microsecond=0)
                    hy=min(y,hour+timedelta(hours=1));hkey=(key[0],hour.isoformat())
                    h=hourly.setdefault(hkey,{'device_id':key[0],'start':hour.isoformat(),**{v:0 for v in STATES}})
                    h[state]+=(hy-hx).total_seconds();hx=hy
                if len(timeline)<500:timeline.append({'device_id':key[0],'start':x.isoformat(),'end':y.isoformat(),'state':state,
                    'app':'' if privacy_excluded else seg['app'],'domain':seg['domain'] if p['share_domains'] and not privacy_excluded else '',
                    'category':category,'foreground_changes':seg['changes'],
                    'domain_attribution':'browser_compatible' if seg['domain'] and compatible else 'unverified_nonbrowser' if seg['domain'] else 'none'})
                x=y
    # Coverage starts at registration or retained observed evidence, not midnight
    # on every day requested. Pre-installation time isn't measured zero usage.
    for device in selected:
        on=start
        while on<=end:
            beginning=max(datetime.combine(on,time.min,zone),coverage_start[device.action_id])
            ending=min(datetime.combine(on+timedelta(days=1),time.min,zone),utc_now())
            if beginning>=ending:on+=timedelta(days=1);continue
            key=(device.action_id,str(on));d=daily.setdefault(key,{'device_id':key[0],'on':key[1],**{k:0 for k in STATES},'captured_seconds':0})
            expected=max(0,(ending-beginning).total_seconds())
            d['untracked_seconds']=max(0,expected-d['captured_seconds']);on+=timedelta(days=1)
    from .personal_modules import read as phone_read
    phone=phone_read(session,s,{'kind':'screen_time','limit':50})
    phone_rows=[r for r in phone['records'] if str(start)<=r['on']<=str(end)]
    return {'timezone':'Asia/Karachi','period':{'start':str(start),'end':str(end)},'policy':p,
        'devices':[{'device_id':d.action_id,'revision':d.proposal['revision'],'state':d.status,
            'label':unpack(d.proposal['ciphertext'],s)['label'],'last_upload_at':d.proposal.get('last_upload_at'),
            'coverage_started_at':coverage_start[d.action_id].isoformat(),
            'last_seen_at':d.proposal.get('last_seen_at'),'collector_state':d.proposal.get('collector_state'),
            'buffered':d.proposal.get('buffered',0),'last_interval_end':d.proposal.get('last_interval_end'),
            'browser_available':d.proposal.get('browser_available',False),
            'sync_request':d.proposal.get('sync_request'),
            'connection':'recent' if d.proposal.get('last_seen_at') and ensure_aware(datetime.fromisoformat(d.proposal['last_seen_at']))>utc_now()-timedelta(minutes=15) else 'not_connected_or_stale'} for d in selected],
        'daily':sorted(daily.values(),key=lambda d:(d['on'],d['device_id'])),
        'top_apps':[{'name':k,'seconds':v} for k,v in sorted(apps.items(),key=lambda kv:-kv[1])[:15]],
        'top_domains':[{'name':k,'seconds':v} for k,v in sorted(domains.items(),key=lambda kv:-kv[1])[:15]],
        'categories':[{'name':k,**v} for k,v in sorted(cats.items(),key=lambda kv:-kv[1]['seconds'])],
        'hourly':sorted(hourly.values(),key=lambda r:(r['start'],r['device_id'])),
        'watchlist':{'domains':[{'name':k,'seconds':v} for k,v in sorted(watch.items(),key=lambda kv:-kv[1])],
            'configured_domains':p['watch_domains'],'notifications_enabled':False,
            'meaning':'Owner-selected sites to avoid, not an automatic malware/safety verdict. No blocking or unsolicited nudges.'},
        'timeline':sorted(timeline,key=lambda r:r['start']),'timeline_truncated':len(timeline)>=500,
        'query_truncated':truncated,'iphone':{'source':'manually_sourced_iphone_screen_time','records':phone_rows,'possibly_incomplete':bool(phone.get('next_before'))},
        'interpretation':'Active = input-active foreground usage, not proven attention/studying. Input idle may include passive reading. Media is separate. Untracked is not proof of sleep/offline. PC and iPhone are separate; overlap/unique total screen time cannot be determined. No XP.'}
