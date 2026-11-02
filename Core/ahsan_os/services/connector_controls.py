"""Typed owner controls over existing prayer/routine services, not permissions."""
from datetime import date
from pydantic import BaseModel,ConfigDict,Field
from typing import Literal
from sqlalchemy import select
from ..models import Event,Profile,utc_now
from .permissions import require
from . import prayers,routine

class Params(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
class PrayerRecord(Params):
    name:Literal['fajr','dhuhr','asr','maghrib','isha']
    state:Literal['completed','not_completed','unknown']
    on:str
    expected_revision:int=Field(ge=0)
class PrayerSettings(Params):
    expected_version:int=Field(ge=1)
    preferences:dict
class PrayerSnooze(Params):
    name:Literal['fajr','dhuhr','asr','maghrib','isha']
    minutes:int=Field(ge=5,le=120)
    expected_version:int=Field(ge=1)
class RoutineUpdate(Params):
    revision:int=Field(ge=0)
    changes:dict

def validate(session,settings,operation,raw):
    if operation=='prayer_record':
        p=PrayerRecord.model_validate(raw).model_dump();require(session,settings,'explicit_logging')
        from zoneinfo import ZoneInfo
        on=date.fromisoformat(p['on'])
        p['on']=on.isoformat()
        if on>utc_now().astimezone(ZoneInfo(prayers.preferences(session,settings).timezone)).date():raise ValueError('Future prayer date')
        old=session.scalar(select(Event).where(Event.user_id==settings.user_id,Event.event_type=='prayer.recorded',Event.payload['prayer'].as_string()==p['name'],Event.payload['date'].as_string()==p['on']).order_by(Event.created_at.desc()).limit(1))
        if (old.payload['revision'] if old else 0)!=p['expected_revision']:raise ValueError('Prayer changed; reload')
        if old and old.payload['state']!=p['state']:require(session,settings,'corrections')
        return p
    if operation in {'prayer_preferences','prayer_snooze'}:
        require(session,settings,'routine_outreach')
        schema=PrayerSettings if operation=='prayer_preferences' else PrayerSnooze
        p=schema.model_validate(raw).model_dump();current=prayers.preferences(session,settings)
        if p['expected_version']!=current.version:raise ValueError('Prayer settings changed; reload')
        if operation=='prayer_preferences':
            # Location use/reminders must be explicit in the exact shown preview.
            clean=prayers.PrayerPreferences.model_validate({**p['preferences'],'version':current.version})
            p['preferences']=prayers.preferences_payload(clean)
        elif p['name'] not in current.reminders:raise ValueError('Prayer reminder is not enabled')
        return p
    if operation=='routine_update':
        require(session,settings,'routine_outreach');p=RoutineUpdate.model_validate(raw).model_dump()
        allowed={'active_pillars','morning','evening','quiet_start','quiet_end','sleep_start','sleep_end'}
        if not p['changes'] or set(p['changes'])-allowed:raise ValueError('Only routine times/pillars; privacy and permissions are separate')
        profile=session.get(Profile,settings.user_id)
        if (profile.revision if profile else 1)!=p['revision']:raise ValueError('Routine changed; reload')
        clean=routine.RoutinePreferences.model_validate({**routine.routine_preferences(session,settings),**p['changes']}).model_dump()
        if len(set(clean['active_pillars']))!=len(clean['active_pillars']) or not set(clean['active_pillars'])<={'business','work','health','learning','ca_studies'}:raise ValueError('Unknown pillar')
        p['preferences']=clean;p.pop('changes');return p
    raise ValueError('Unsupported owner control')

def execute(session,settings,operation,p,source):
    # Preview parameters are immutable; each execution rechecks policy/revisions.
    if operation=='routine_update':
        require(session,settings,'routine_outreach')
        result=routine.save_routine(session,settings,p['preferences'],p['revision'])
        return {'type':operation,'state':'canonical_saved',**result,'message':'Routine saved; future check-ins follow these times and existing suppression rules. No message delivery is claimed.'}
    validate(session,settings,operation,p)
    if operation=='prayer_record':
        result=prayers.record(session,settings,**p,source_id=source)
        from ..models import ProjectionOutbox
        jobs=list(session.scalars(select(ProjectionOutbox.job_id).where(ProjectionOutbox.event_id==result['event_id'])))
        return {'type':operation,'state':'canonical_saved',**result,'new_xp':0,'job_ids':jobs}
    if operation=='prayer_preferences':
        result=prayers.save_preferences(session,settings,p['preferences'],p['expected_version'])
        return {'type':operation,'state':'canonical_saved','preferences':result,'message':'Prayer preferences saved. Future eligible reminders are separate from delivered notifications.'}
    result=prayers.snooze(session,settings,p['name'],p['minutes'],source)
    return {'type':operation,'state':'queued',**result}

def read(session,settings,name,args):
    if name=='workspace_controls':
        if args:raise ValueError('No control query arguments')
        from .dashboard import clock_metadata
        from .permissions import policy
        profile=session.get(Profile,settings.user_id)
        return {**clock_metadata(session,settings),'routine':routine.routine_preferences(session,settings),'routine_revision':profile.revision if profile else 1,
            'prayer_preferences':prayers.preferences_payload(prayers.preferences(session,settings)),
            'permissions':policy(session,settings).model_dump(),
            'notice':'Reading settings does not enable reminders. No continuous location tracking; privacy/permissions are not editable through these controls.'}
    if name=='prayer_history':
        if set(args)-{'days'} or type(args.get('days',7))!=int or not 1<=args.get('days',7)<=90:raise ValueError('Invalid prayer history window')
        return {'days':prayers.history(session,settings,args.get('days',7)),'notice':'Unlogged remains unknown. No prayer score or XP.'}
    if name=='prayer_timings':
        if args:raise ValueError('No timing query arguments')
        p=prayers.preferences(session,settings)
        return prayers.preview_timings(prayers.preferences_payload(p))
    raise ValueError('Unknown control read')
