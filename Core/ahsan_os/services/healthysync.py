"""HealthySync adapter: bounded uploads, encrypted rollups, no raw health archive.

Contract: megabyte0x/healthykit backend/schemas.py, schema 1/2, 3 Nov 2026.
HealthKit daily statistics are authoritative over raw cumulative samples. A raw
deletion invalidates its rollup until reread; it never silently subtracts guesses.
"""
from collections import defaultdict
from datetime import datetime,timedelta,timezone
from dataclasses import replace
import hashlib,hmac,json
from uuid import UUID
from zoneinfo import ZoneInfo
from pydantic import BaseModel,ConfigDict,Field,field_validator,model_validator
from sqlalchemy import select
from ..models import CoachAction,Metric,Event,ConnectionStatus,utc_now
from ..operational_time import policy_date_for
from ..schemas import EventCreate,PrivacyClass
from .chatgpt_gateway import pack,unpack
from .owner_lock import lock_owner
from .event_store import canonical_hash,create_event
from .connections import record_connection
from .pulshealth import CandidateMetric,_upsert_current_metric

# Existing approved activity/vital/body measurements only. Arbitrary metadata,
# routes, clinical records and reproductive data do not enter canonical storage.
TYPES={
 'step_count':('steps','count','sum'), 'active_energy':('active_energy','kcal','sum'),
 'basal_energy':('resting_energy','kcal','sum'), 'apple_exercise_time':('workout_minutes','min','sum'),
 'apple_move_time':('move_minutes','min','sum'),'apple_stand_time':('stand_minutes','min','sum'),
 'distance_walking_running':('walking_running_distance','m','sum'),
 'distance_cycling':('cycling_distance','m','sum'),'distance_swimming':('swimming_distance','m','sum'),
 'flights_climbed':('flights_climbed','count','sum'),
 'heart_rate':('heart_rate_average','count/min','average'),
 'resting_heart_rate':('resting_heart_rate','count/min','average'),
 'hrv_sdnn':('hrv_sdnn','ms','average'),'oxygen_saturation':('oxygen_saturation_average','%','average'),
 'respiratory_rate':('respiratory_rate_average','count/min','average'),
 'vo2_max':('vo2_max','ml/kg*min','average'), 'walking_heart_rate_average':('walking_heart_rate_average','count/min','average'),
 'body_mass':('body_weight','kg','latest'),'body_mass_index':('bmi','count','latest'),
 'body_fat_percentage':('body_fat_percentage','%','latest'),'lean_body_mass':('lean_body_mass','kg','latest'),
 'apple_sleeping_wrist_temperature':('sleeping_wrist_temperature','degC','average')}
STAGES={'in_bed':0,'asleep_unspecified':1,'awake':2,'asleep_core':3,'asleep_deep':4,'asleep_rem':5}

class Input(BaseModel):
    model_config=ConfigDict(extra='ignore',allow_inf_nan=False)
class Window(Input):
    start:datetime;end:datetime
    @model_validator(mode='after')
    def times(self):
        if self.start.tzinfo is None or self.end.tzinfo is None or self.end<self.start:raise ValueError('Offsets and ordered dates required')
        self.start=self.start.astimezone(timezone.utc);self.end=self.end.astimezone(timezone.utc)
        return self
class Reading(Window):
    start:datetime=Field(alias='start_at')
    end:datetime=Field(alias='end_at')
    id:str=Field(min_length=1,max_length=256)
    type:str=Field(max_length=128)
    value:float
    unit:str=Field(max_length=64)
    source_name:str=Field(max_length=256)
    source_bundle_id:str|None=Field(default=None,max_length=256)
    metadata:dict=Field(default_factory=dict)
class Workout(Window):
    start:datetime=Field(alias='start_at')
    end:datetime=Field(alias='end_at')
    id:str=Field(min_length=1,max_length=256)
    activity_type:str=Field(max_length=100)
    duration_seconds:float=Field(ge=0,le=172800)
    active_energy_kcal:float|None=Field(default=None,ge=0)
    total_energy_kcal:float|None=Field(default=None,ge=0)
    distance_meters:float|None=Field(default=None,ge=0)
    source_name:str=Field(max_length=256)
    source_bundle_id:str|None=Field(default=None,max_length=256)
class Deletion(Input):
    id:str=Field(min_length=1,max_length=256)
    kind:str=Field(pattern='^(metric|workout)$')
class Payload(Input):
    device_id:str=Field(min_length=1,max_length=128)
    export_id:UUID
    generated_at:datetime
    timezone:str=Field(max_length=64)
    source:str=Field(max_length=64)
    schema_version:int=Field(ge=1,le=2)
    date_range:Window
    metrics:list[Reading]=Field(default_factory=list,max_length=5000)
    workouts:list[Workout]=Field(default_factory=list,max_length=2000)
    deletions:list[Deletion]=Field(default_factory=list,max_length=5000)
    @field_validator('generated_at')
    @classmethod
    def aware(cls,v):
        if v.tzinfo is None or v>utc_now()+timedelta(minutes=10):raise ValueError('Invalid export time')
        return v.astimezone(timezone.utc)
    @field_validator('timezone')
    @classmethod
    def zone(cls,v):ZoneInfo(v);return v

def digest(s,*values):
    return hmac.new(s.healthysync_ingest_secret.encode(),json.dumps(values,sort_keys=True).encode(),hashlib.sha256).hexdigest()
def state_row(session,s,kind,key):
    return session.scalar(select(CoachAction).where(CoachAction.user_id==s.user_id,
        CoachAction.action_type=='healthysync_'+kind,CoachAction.idempotency_key==key))
def new_state(session,s,kind,key,value):
    row=CoachAction(user_id=s.user_id,action_type='healthysync_'+kind,idempotency_key=key,status='completed',proposal=value)
    session.add(row);session.flush();return row
def withdraw(session,s,partition,day):
    for metric in session.scalars(select(Metric).join(Event).where(Event.user_id==s.user_id,Metric.source=='apple_health',Metric.operational_date==day)):
        if (metric.provenance or {}).get('source_partition')==partition:
            metric.provenance={**metric.provenance,'withdrawn_at':utc_now().isoformat(),'reason':'HealthKit deletion; awaiting refreshed snapshot'}

def ingest(session,s,raw,device_header):
    p=Payload.model_validate(raw)
    if device_header!=p.device_id:raise ValueError('Device header mismatch')
    lock_owner(session,s.user_id)
    from .permissions import require
    require(session,s,'explicit_logging')
    device=digest(s,p.device_id);bound=state_row(session,s,'device','healthysync-device')
    if bound and bound.proposal['device']!=device:raise PermissionError('Different device; owner must pair separately')
    if not bound:new_state(session,s,'device','healthysync-device',{'device':device})
    fingerprint=canonical_hash(p.model_dump(mode='json'));batch_key='healthy-batch:'+digest(s,device,str(p.export_id))
    prior=state_row(session,s,'batch',batch_key)
    if prior:
        if prior.proposal['fingerprint']!=fingerprint:raise ValueError('Export identity changed')
        return prior.proposal['result']
    result={'ok':True,'received':0,'duplicates':0,'deleted':0,'ignored_by_policy':0,'awaiting_snapshot':0}
    sleep={'samples':[],'deletions':[]};dirty={};workout_days=set()
    def day(at):return policy_date_for(at,s.operational_timezone,s)
    def bucket(t,on):
        key='healthy-day:'+digest(s,device,t,str(on))
        if key in dirty:return key,*dirty[key]
        row=state_row(session,s,'day',key)
        value=unpack(row.proposal['ciphertext'],s) if row else {'type':t,'on':str(on),'count':0,'sum':0,'snapshot':False,'valid':True}
        dirty[key]=(row,value);return key,row,value
    def record(kind,item,normalized=None):
        key='healthy-record:'+digest(s,device,kind,item.id);row=state_row(session,s,'record',key)
        fp=canonical_hash(normalized if normalized is not None else item.model_dump(mode='json',exclude={'metadata'}))
        snapshot=kind=='metric' and bool(getattr(item,'metadata',{}).get('aggregation'))
        if row and (row.proposal.get('deleted') or (not snapshot and row.proposal.get('fingerprint')==fp) or row.proposal.get('generated_at','')>p.generated_at.isoformat()):
            result['duplicates']+=1;return None
        return key,row,fp
    for item in p.metrics:
        if item.type=='sleep_analysis':
            stage=STAGES.get(item.metadata.get('sleep_stage'))
            if stage is None or item.end-item.start>timedelta(hours=48) or item.start>=item.end:raise ValueError('Invalid sleep sample')
            identity=str(UUID(item.id.removeprefix('healthkit:')))
            normalized={'uuid':identity,'type':'HKCategoryTypeIdentifierSleepAnalysis','kind':'category',
                'start':item.start.timestamp()*1000,'end':item.end.timestamp()*1000,'category':stage,
                'sourceName':item.source_name,'sourceBundleID':item.source_bundle_id or ''}
            seen=record('metric',item,normalized)
            if not seen:continue
            key,row,fp=seen
            if row:raise ValueError('Immutable sleep identity changed')
            sleep['samples'].append(normalized)
            new_state(session,s,'record',key,{'fingerprint':fp,'generated_at':p.generated_at.isoformat(),'sleep_uuid':identity,'kind':'metric'})
            result['received']+=1;continue
        if item.type not in TYPES:result['ignored_by_policy']+=1;continue
        name,unit,mode=TYPES[item.type]
        wire_unit={'minutes':'min','percent':'%','mL/kg/min':'ml/kg*min'}.get(item.unit,item.unit)
        if wire_unit!=unit or (item.value<0 and item.type!='apple_sleeping_wrist_temperature'):raise ValueError('Unsupported unit or value')
        aggregation=item.metadata.get('aggregation')
        normalized={'type':item.type,'value':item.value,'unit':unit,'start':item.start.isoformat(),'end':item.end.isoformat(),'aggregation':aggregation}
        seen=record('metric',item,normalized)
        if not seen:continue
        key,row,fp=seen
        on=day(item.end-timedelta(microseconds=1) if aggregation else item.end)
        bkey,brow,b=bucket(item.type,on)
        if row and not aggregation:raise ValueError('Changed raw measurement requires daily backfill')
        if aggregation not in {None,'daily_sum','daily_average'}:raise ValueError('Unsupported aggregation')
        if aggregation and aggregation!=('daily_sum' if mode=='sum' else 'daily_average'):raise ValueError('Aggregation does not match measurement')
        if aggregation:
            if item.end-item.start>timedelta(days=1,minutes=1):raise ValueError('Daily snapshot required')
            if p.generated_at.isoformat()>=b.get('generated_at',''):
                b.update(count=1,sum=item.value,latest=item.value,snapshot=True,valid=True,generated_at=p.generated_at.isoformat())
        elif not b['snapshot'] and b['valid']:
            b.update(count=b['count']+1,sum=b['sum']+item.value)
            if item.end.isoformat()>=b.get('latest_end',''):
                b.update(latest=item.value,latest_end=item.end.isoformat())
        else:result['awaiting_snapshot']+=1
        b['start']=min(b.get('start',item.start.isoformat()),item.start.isoformat());b['end']=max(b.get('end',item.end.isoformat()),item.end.isoformat())
        value={'fingerprint':fp,'generated_at':p.generated_at.isoformat(),'kind':'metric','bucket':bkey,'type':item.type,'on':str(on)}
        if row:row.proposal=value
        else:new_state(session,s,'record',key,value)
        result['received']+=1
    for item in p.workouts:
        seen=record('workout',item)
        if not seen:continue
        key,row,fp=seen;on=day(item.end);workout_days.add(on)
        if row:workout_days.add(datetime.fromisoformat(row.proposal['on']).date())
        # Only a low-frequency numerical workout summary, not routes or metadata.
        value={'fingerprint':fp,'generated_at':p.generated_at.isoformat(),'kind':'workout','on':str(on),'device':device,
            'ciphertext':pack(item.model_dump(mode='json'),s)}
        if row:row.proposal=value
        else:new_state(session,s,'record',key,value)
        result['received']+=1
    for deletion in p.deletions:
        key='healthy-record:'+digest(s,device,deletion.kind,deletion.id);row=state_row(session,s,'record',key)
        old=row.proposal if row else {}
        if old.get('deleted'):result['duplicates']+=1;continue
        if old.get('sleep_uuid'):sleep['deletions'].append({'type':'HKCategoryTypeIdentifierSleepAnalysis','uuid':old['sleep_uuid']})
        elif old.get('bucket'):
            bkey,brow,b=bucket(old['type'],datetime.fromisoformat(old['on']).date());b['valid']=False
            withdraw(session,s,'healthy:'+device+':'+old['type'],datetime.fromisoformat(old['on']).date());result['awaiting_snapshot']+=1
        elif old.get('kind')=='workout':workout_days.add(datetime.fromisoformat(old['on']).date())
        value={k:v for k,v in old.items() if k!='ciphertext'}|{'deleted':True,'kind':deletion.kind}
        if row:row.proposal=value
        else:new_state(session,s,'record',key,value)
        result['deleted']+=1
    session.flush()
    event,_=create_event(session,EventCreate(source='healthysync',source_event_id=str(p.export_id),event_type='health.daily_aggregates',
        occurred_at_utc=p.generated_at,source_timezone=p.timezone,operational_timezone=s.operational_timezone,
        privacy_class=PrivacyClass.AGGREGATE_ONLY,payload={'transport':'healthysync','raw_samples_persisted':False,**{k:v for k,v in result.items() if k!='ok'}}),s)
    candidates=[]
    for key,(row,b) in dirty.items():
        if row:row.proposal={'ciphertext':pack(b,s)}
        else:new_state(session,s,'day',key,{'ciphertext':pack(b,s)})
        if not b['valid'] or not b['count']:continue
        name,unit,mode=TYPES[b['type']]
        if mode=='sum' and not b['snapshot']:
            # Only HealthKit's statistics resolve overlapping phone/watch sources.
            # Raw cumulative contributions are not presented as a daily total.
            result['awaiting_snapshot']+=1
            continue
        value=b['latest'] if mode=='latest' else b['sum']/b['count'] if mode=='average' else b['sum']
        candidates.append(CandidateMetric(name=name,operational_date=datetime.fromisoformat(b['on']).date(),
            start=datetime.fromisoformat(b['start']),end=datetime.fromisoformat(b['end']),unit=unit,value_number=value,
            provenance={'transport':'healthysync','source_partition':'healthy:'+device+':'+b['type'],'source_label':'Apple Health',
                'coverage':'healthkit_daily_snapshot' if b['snapshot'] else 'incremental_partial'}))
    from .health_observations import record_observations,observation_candidates,bind_observation_evidence
    touched=record_observations(session,sleep,s,event.event_id)
    candidates.extend(c for c in observation_candidates(session,s,s.operational_timezone,touched)
        if c.name.startswith(('sleep_','in_bed_')) or c.name in {'sleep_duration','time_in_bed'})
    if workout_days:
        rows=session.scalars(select(CoachAction).where(CoachAction.user_id==s.user_id,CoachAction.action_type=='healthysync_record',
            CoachAction.proposal['kind'].as_string()=='workout',CoachAction.proposal['device'].as_string()==device,
            CoachAction.proposal['on'].as_string().in_([str(d) for d in workout_days])))
        groups=defaultdict(list)
        for row in rows:
            v=row.proposal
            if v.get('device')==device and v.get('kind')=='workout' and not v.get('deleted') and v.get('on') in {str(d) for d in workout_days}:
                groups[v['on']].append(unpack(v['ciphertext'],s))
        for on in workout_days:
            partition='healthy:'+device+':workouts';values=groups[str(on)]
            withdraw(session,s,partition,on)
            if not values:continue
            measurements={'workout_sessions':(len(values),'count'),'workout_duration':(sum(v['duration_seconds'] for v in values)/60,'min')}
            for field,name,unit in [('active_energy_kcal','workout_active_energy','kcal'),('total_energy_kcal','workout_energy','kcal'),('distance_meters','workout_distance','m')]:
                if all(v.get(field) is not None for v in values):measurements[name]=(sum(v[field] for v in values),unit)
            for name,(number,unit) in measurements.items():
                candidates.append(CandidateMetric(name=name,operational_date=on,start=min(datetime.fromisoformat(v['start']) for v in values),
                    end=max(datetime.fromisoformat(v['end']) for v in values),unit=unit,value_number=number,
                    provenance={'transport':'healthysync','source_partition':partition,'source_label':'Apple Health'}))
    for candidate in candidates:
        _upsert_current_metric(session,event,replace(candidate,provenance={**candidate.provenance,'transport':'healthysync'}),source='apple_health')
    bind_observation_evidence(session,s,event,candidates)
    # Reuse the existing idempotent projections; ingestion alone is not a
    # successful Sheets/notebook delivery. Historical blocked jobs stay untouched.
    if candidates:
        from .event_store import queue_projection
        for target in ('dashboard','sheets','obsidian'):
            queue_projection(session,event_id=event.event_id,user_id=s.user_id,target=target,
                job_type='event_projection',payload={'event_id':event.event_id},
                dedupe_key=f'event:{event.event_id}:{target}')
    new_state(session,s,'batch',batch_key,{'fingerprint':fingerprint,'result':result})
    old=session.get(ConnectionStatus,'apple_health')
    prior_names=(old.details or {}).get('metrics_received',[]) if old else []
    details={'transport':'healthysync','metrics_received':sorted(set(prior_names)|{c.name for c in candidates}),
        'ignored_by_policy':result['ignored_by_policy'],'awaiting_snapshot':result['awaiting_snapshot'],'raw_samples_persisted':False}
    record_connection(session,'healthysync',status='connected',success=True,details=details)
    if candidates:record_connection(session,'apple_health',status='healthy',success=True,details=details)
    return result
