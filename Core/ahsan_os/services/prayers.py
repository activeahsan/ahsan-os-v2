"""Explicit prayer records, opt-in timing lookup and bounded cached reminders."""
import re
from datetime import date,datetime,timedelta,timezone
from zoneinfo import ZoneInfo
import httpx
from pydantic import BaseModel,ConfigDict,Field,model_validator
from typing import Literal
from sqlalchemy import select
from ..models import Event,Profile,utc_now
from ..schemas import EventCreate
from .event_store import create_event,canonical_hash,queue_projection
from .owner_lock import lock_owner

NAMES=('fajr','dhuhr','asr','maghrib','isha')
ALIASES={'fajar':'fajr','fajr':'fajr','dhuhr':'dhuhr','zuhr':'dhuhr','zohr':'dhuhr','zohar':'dhuhr','dohr':'dhuhr','asr':'asr','asar':'asr','maghrib':'maghrib','magrib':'maghrib','isha':'isha','ishaa':'isha'}


class ApproximateLocation(BaseModel):
    """One owner-approved point, not a location stream. Never retain GPS precision."""
    model_config=ConfigDict(extra='forbid')
    latitude:float=Field(ge=-90,le=90,allow_inf_nan=False,strict=True)
    longitude:float=Field(ge=-180,le=180,allow_inf_nan=False,strict=True)

    @model_validator(mode='after')
    def coarse(self):
        self.latitude=round(self.latitude,2)
        self.longitude=round(self.longitude,2)
        return self


class PrayerPreferences(BaseModel):
    model_config=ConfigDict(extra='forbid')
    version:int=Field(default=1,ge=1)
    city:str|None=Field(default=None,min_length=1,max_length=100)
    country:str|None=Field(default=None,min_length=1,max_length=100)
    timezone:str='Asia/Karachi'
    method:int|None=Field(default=None,ge=0,le=99)
    school:Literal[0,1]|None=None
    reminders:list[Literal['fajr','dhuhr','asr','maghrib','isha']]=Field(default_factory=list,max_length=5)
    fajr_quiet_exception:bool=False
    adjustments:dict[str,int]=Field(default_factory=dict)
    location:ApproximateLocation|None=None

    @model_validator(mode='after')
    def valid(self):
        try:ZoneInfo(self.timezone)
        except KeyError:raise ValueError('Unknown prayer timezone') from None
        if len(set(self.reminders))!=len(self.reminders):raise ValueError('Duplicate prayer reminder')
        if self.reminders and (not self.location and (not self.city or not self.country) or self.method is None or self.school is None):
            raise ValueError('Location, calculation method and Asr convention are required')
        if any(k not in NAMES or type(v) is not int or not -60<=v<=60 for k,v in self.adjustments.items()):
            raise ValueError('Invalid prayer adjustment')
        return self


def preferences_payload(p):
    # Keep the old response shape for accounts that have not opted into coordinates.
    return p.model_dump(exclude={'location'} if p.location is None else set())


def preferences(session,settings):
    profile=session.get(Profile,settings.user_id)
    return PrayerPreferences.model_validate((profile.profile_data or {}).get('prayer_preferences',{}) if profile else {})


def save_preferences(session,settings,raw,expected_version):
    profile=lock_owner(session,settings.user_id);current=preferences(session,settings)
    if current.version!=expected_version:raise ValueError('Prayer preferences changed; reload')
    clean=PrayerPreferences.model_validate({**raw,'version':current.version+1})
    profile.profile_data={**profile.profile_data,'prayer_preferences':preferences_payload(clean),'prayer_snoozes':{}}
    from ..models import ProjectionOutbox
    # A changed location/timetable must not leave yesterday's queued times active.
    for job in session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,
            ProjectionOutbox.target=='telegram',ProjectionOutbox.status=='pending')):
        if job.payload.get('prayer'):
            job.status='cancelled';job.last_error='prayer_preferences_changed'
    return preferences_payload(clean)


def record(session,settings,*,name,state,on,source_id,expected_revision=None):
    from .permissions import require
    require(session,settings,'explicit_logging');lock_owner(session,settings.user_id)
    name=ALIASES.get(name.lower());on=date.fromisoformat(on) if isinstance(on,str) else on
    if not name or state not in {'completed','not_completed','unknown'}:raise ValueError('Invalid prayer record')
    if on>utc_now().astimezone(ZoneInfo(preferences(session,settings).timezone)).date():raise ValueError('Future prayer date')
    source=f'{settings.user_id}:prayer:{source_id}'
    existing=session.scalar(select(Event).where(Event.user_id==settings.user_id,Event.source=='prayer',Event.source_event_id==source))
    if existing:
        if any(existing.payload.get(k)!=v for k,v in {'prayer':name,'state':state,'date':on.isoformat()}.items()):raise ValueError('Prayer submission conflict')
        return {'event_id':existing.event_id,'revision':existing.payload['revision'],'created':False,'message':f'{name.title()}: already recorded; no XP.'}
    previous=session.scalar(select(Event).where(Event.user_id==settings.user_id,Event.event_type=='prayer.recorded',
        Event.payload['prayer'].as_string()==name,Event.payload['date'].as_string()==on.isoformat()).order_by(Event.created_at.desc()).limit(1))
    revision=previous.payload['revision'] if previous else 0
    if expected_revision is not None and expected_revision!=revision:raise ValueError('Prayer record changed; reload')
    event,_=create_event(session,EventCreate(source='prayer',source_event_id=source,event_type='prayer.recorded',
        occurred_at_utc=utc_now(),source_timezone=preferences(session,settings).timezone,
        operational_timezone=preferences(session,settings).timezone,privacy_class='non_sensitive',
        payload={'prayer':name,'state':state,'date':on.isoformat(),'revision':revision+1,
            'evidence_kind':'self_reported','safe_summary':name.title()+': '+state.replace('_',' ')},confidence=1),settings)
    for target in ('dashboard','sheets','obsidian'):
        queue_projection(session,event_id=event.event_id,target=target,job_type='prayer_recorded',
            payload={'event_id':event.event_id},dedupe_key=f'prayer:{event.event_id}:{target}')
    return {'event_id':event.event_id,'revision':revision+1,'created':True,
        'message':f'{name.title()}: {state.replace("_"," ")} on {on.isoformat()} (self-reported). No prayer XP or score.'}


def history(session,settings,days=7):
    now=utc_now().astimezone(ZoneInfo(preferences(session,settings).timezone)).date()
    start=now-timedelta(days=days-1)
    rows=session.scalars(select(Event).where(Event.user_id==settings.user_id,Event.event_type=='prayer.recorded',
        Event.payload['date'].as_string()>=start.isoformat(),Event.payload['date'].as_string()<=now.isoformat()).order_by(Event.created_at))
    values={(r.payload['date'],r.payload['prayer']):{'state':r.payload['state'],'revision':r.payload['revision'],'event_id':r.event_id} for r in rows}
    return [{'date':(start+timedelta(days=i)).isoformat(),'prayers':{name:values.get(((start+timedelta(days=i)).isoformat(),name),{'state':'unknown','revision':0,'event_id':None}) for name in NAMES}} for i in range(days)]


def from_text(session,settings,text,source_id,timezone_name):
    if '?' in text or text.strip().startswith(('>','"','“')):return []
    from .telegram_facts import _actual_date
    on=_actual_date(text,timezone_name) or utc_now().astimezone(ZoneInfo(timezone_name)).date().isoformat()
    result=[];corrections=[]
    for index,clause in enumerate(re.split(r'[\n;]+',text)):
        names={ALIASES[word.lower()] for word in re.findall(r'\b(?:'+ '|'.join(ALIASES)+r')\b',clause,re.I)}
        if not names:continue
        if re.search(r'\b(?:will|plan|going to|tomorrow|might)\b',clause,re.I):continue
        state='not_completed' if re.search(r"\b(?:didn't|did not|not|missed)\b",clause,re.I) else 'completed' if re.search(r'\b(?:prayed|done|completed|finished)\b',clause,re.I) else None
        if not state:continue
        for name in sorted(names):
            from .turn_accounting import claim
            if not claim(session,settings,source_id,'prayer:'+on+':'+name,draft=clause):
                result.append('Eight-action limit reached; remaining prayer entry retained encrypted and unexecuted.');continue
            previous=session.scalar(select(Event).where(Event.user_id==settings.user_id,Event.event_type=='prayer.recorded',
                Event.payload['prayer'].as_string()==name,Event.payload['date'].as_string()==on).order_by(Event.created_at.desc()).limit(1))
            if previous and previous.payload['state']!=state:
                corrections.append({'name':name,'state':state,'on':on,'expected_revision':previous.payload['revision']});continue
            result.append(record(session,settings,name=name,state=state,on=on,source_id=f'{source_id}:{index}:{name}')['message'])
    if corrections:
        import base64,json
        from ..models import CoachAction
        from .permissions import require,policy_fingerprint
        from .conversation_history import encrypt_history
        require(session,settings,'corrections')
        data={'operation':'prayer_correction_batch','parameters':{'items':corrections}}
        session.add(CoachAction(user_id=settings.user_id,action_type='telegram_change',status='proposed',idempotency_key=source_id,
            proposal={'ciphertext':base64.b64encode(encrypt_history(json.dumps(data).encode(),settings)).decode(),
                'fingerprint':canonical_hash(data),'policy_fingerprint':policy_fingerprint(session,settings),
                'expires_at':(utc_now()+timedelta(minutes=30)).isoformat()}));session.flush()
        result.append('Prayer correction preview: '+'; '.join(f'{x["name"].title()} on {x["on"]} → {x["state"].replace("_"," ")}' for x in corrections)+
            '. Reply confirm to apply these exact changes. Original history stays; no XP changes.')
    return result


def lookup_timings(p,on,*,client=None):
    """Explicit preview or scheduler lookup; never saves preferences or enables jobs."""
    if (not p.location and (not p.city or not p.country)) or p.method is None or p.school is None:
        raise ValueError('Choose location, calculation method and Asr convention')
    own=client is None;client=client or httpx.Client(timeout=8,follow_redirects=False)
    try:
        params={'method':p.method,'school':p.school,'timezonestring':p.timezone}
        route='timingsByCity'
        if p.location:
            route='timings';params.update(p.location.model_dump())
        else:params.update({'city':p.city,'country':p.country})
        response=client.get('https://api.aladhan.com/v1/'+route+'/'+on.strftime('%d-%m-%Y'),params=params)
        response.raise_for_status()
        if len(response.content)>262144:raise ValueError('Prayer response limit')
        data=response.json()['data']
        if data['meta']['timezone']!=p.timezone or data['date']['gregorian']['date']!=on.strftime('%d-%m-%Y'):
            raise ValueError('Prayer response date/timezone mismatch')
        timings={}
        for name in NAMES:
            match=re.fullmatch(r'(\d{2}):(\d{2})(?:\s*\([^)]{1,16}\))?',str(data['timings'][name.title()]))
            if not match:raise ValueError('Invalid prayer time')
            at=datetime(on.year,on.month,on.day,int(match[1]),int(match[2]),tzinfo=ZoneInfo(p.timezone))+timedelta(minutes=p.adjustments.get(name,0))
            timings[name]=at.astimezone(timezone.utc).isoformat()
        return {'status':'received','date':on.isoformat(),'timings':timings,'preferences_version':p.version}
    except (httpx.HTTPError,ValueError,KeyError,TypeError):return {'status':'unavailable','timings':{}}
    finally:
        if own:client.close()


def preview_timings(raw,*,client=None):
    p=PrayerPreferences.model_validate(raw)
    on=utc_now().astimezone(ZoneInfo(p.timezone)).date()
    return {**lookup_timings(p,on,client=client),'timezone':p.timezone,'saved':False,
        'source':'AlAdhan','source_url':'https://aladhan.com/prayer-times-api'}


def fetch_timings(session,settings,on,*,client=None):
    p=preferences(session,settings)
    if not p.reminders:return {'status':'disabled','timings':{}}
    profile=lock_owner(session,settings.user_id)
    key=canonical_hash({'preferences':p.model_dump(),'date':on.isoformat()})
    cache=(profile.profile_data or {}).get('prayer_timing_cache',{})
    if key in cache:return {**cache[key],'status':'cached'}
    value=lookup_timings(p,on,client=client)
    if value['status']=='received':
        profile.profile_data={**profile.profile_data,'prayer_timing_cache':{**dict(list(cache.items())[-7:]),key:value}}
    return value


def schedule(session,settings,now):
    from ..models import ProjectionOutbox
    p=preferences(session,settings)
    if not p.reminders:return 0
    profile=lock_owner(session,settings.user_id)
    if profile.travel_timezone and profile.travel_until and profile.travel_until>=now.astimezone(ZoneInfo(p.timezone)).date():
        return 0  # Do not reuse home-city timings for unknown travel location.
    from .checkins import _enqueue
    from .routine import routine_preferences,is_quiet
    from .permissions import policy
    if not policy(session,settings).routine_outreach:return 0
    on=now.astimezone(ZoneInfo(p.timezone)).date()
    timing=fetch_timings(session,settings,on)
    if not timing['timings']:return 0
    latest=history(session,settings,1)[0]['prayers'];count=0
    for name in p.reminders:
        delivered=session.scalar(select(ProjectionOutbox.job_id).where(ProjectionOutbox.user_id==settings.user_id,
            ProjectionOutbox.target=='telegram',ProjectionOutbox.status=='completed',
            ProjectionOutbox.payload['prayer'].as_string()==name,
            ProjectionOutbox.payload['prayer_date'].as_string()==on.isoformat()).limit(1))
        if delivered:continue  # Changing location must not repeat a delivered daily prayer reminder.
        snoozed=(profile.profile_data or {}).get('prayer_snoozes',{}).get(on.isoformat()+':'+name)
        if snoozed:continue  # The explicit snoozed occurrence owns this day's reminder.
        due=datetime.fromisoformat(timing['timings'][name])
        if not due<=now<due+timedelta(hours=2) or latest[name]['state']!='unknown':continue
        exception=name=='fajr' and p.fajr_quiet_exception
        if is_quiet(now.astimezone(ZoneInfo(p.timezone)),routine_preferences(session,settings)) and not exception:continue
        count+=_enqueue(session,settings,f'prayer:{settings.user_id}:{on}:{name}:{p.version}',
            name.title()+' reminder. If you want to record it, reply “'+name.title()+' done”. Unlogged remains unknown.',
            prayer=name,prayer_date=on.isoformat(),prayer_preferences_version=p.version,fajr_quiet_exception=exception,expires_at=(due+timedelta(hours=2)).isoformat())
    return count


def snooze(session,settings,name,minutes,source_id):
    from .checkins import _enqueue
    from ..models import ProjectionOutbox
    p=preferences(session,settings)
    if name not in p.reminders or type(minutes) is not int or not 5<=minutes<=120:
        raise ValueError('Choose an enabled prayer and 5–120 minutes')
    profile=lock_owner(session,settings.user_id);now=utc_now();on=now.astimezone(ZoneInfo(p.timezone)).date().isoformat()
    key=f'prayer-snooze:{settings.user_id}:{source_id}'
    existing=session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.dedupe_key==key))
    if existing:
        if existing.payload.get('prayer')!=name or existing.payload.get('snooze_minutes')!=minutes:raise ValueError('Snooze submission conflict')
        return {'job_id':existing.job_id,'message':'Already snoozed; no duplicate reminder.'}
    for job in session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,
        ProjectionOutbox.target=='telegram',ProjectionOutbox.status=='pending')):
        if job.payload.get('prayer')==name and job.payload.get('prayer_date')==on:
            job.status='cancelled';job.last_error='owner_snoozed'
    due=now+timedelta(minutes=minutes)
    _enqueue(session,settings,key,name.title()+' reminder, as requested. Unlogged remains unknown.',
        prayer=name,prayer_date=on,prayer_preferences_version=p.version,snooze_minutes=minutes,requested_notification=True,expires_at=(due+timedelta(hours=2)).isoformat())
    job=session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.dedupe_key==key))
    job.available_at=due
    saved={k:v for k,v in (profile.profile_data or {}).get('prayer_snoozes',{}).items() if k.startswith(on+':')}
    profile.profile_data={**profile.profile_data,'prayer_snoozes':{**saved,on+':'+name:due.isoformat()}}
    return {'job_id':job.job_id,'message':f'{name.title()} reminder snoozed {minutes} minutes. No completion was recorded.'}
