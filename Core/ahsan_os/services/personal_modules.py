"""Encrypted Learning and sourced Screen Time records; no model calls or new XP.

Existing immutable completion evidence may be linked, never recreated. All writes
use the connector's owner-bound preview transaction. History is append-only.
"""
from datetime import date
from typing import Literal
from zoneinfo import ZoneInfo
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, or_, and_
from ..models import CoachAction, Event, utc_now
from ..privacy import deterministic_privacy
from .permissions import require
from .owner_lock import lock_owner
from .event_store import canonical_hash


class Record(BaseModel):
    model_config=ConfigDict(extra='forbid')
    record_id:str|None=Field(default=None,min_length=1,max_length=36)
    expected_revision:int|None=Field(default=None,ge=1,strict=True)

    @model_validator(mode='after')
    def revision_target(self):
        if bool(self.record_id)!=(self.expected_revision is not None):
            raise ValueError('Updates require the exact record and revision')
        return self


class Book(Record):
    title:str=Field(min_length=1,max_length=300)
    author:str=Field(default='',max_length=200)
    position:str=Field(default='',max_length=200)
    status:Literal['planned','reading','finished','paused']='reading'


class Word(BaseModel):
    model_config=ConfigDict(extra='forbid')
    word:str=Field(min_length=1,max_length=100)
    meaning:str=Field(min_length=1,max_length=1000)


class ReadingSession(Record):
    book_id:str=Field(min_length=1,max_length=36)
    on:date
    position:str=Field(min_length=1,max_length=200)
    minutes:int|None=Field(default=None,ge=1,le=1440,strict=True)
    read:str=Field(default='',max_length=5000)
    recall:str=Field(default='',max_length=5000)
    relate:str=Field(default='',max_length=5000)
    respond:str=Field(default='',max_length=5000)
    vocabulary:list[Word]=Field(default_factory=list,max_length=30)
    review_due:date|None=None
    completed_activity_id:str|None=Field(default=None,min_length=1,max_length=36)


class ReadingReview(Record):
    session_id:str=Field(min_length=1,max_length=36)
    on:date
    recall:str=Field(min_length=1,max_length=5000)
    application:str=Field(default='',max_length=5000)
    next_review:date|None=None


class AppTime(BaseModel):
    model_config=ConfigDict(extra='forbid')
    app:str=Field(min_length=1,max_length=100)
    minutes:int=Field(ge=0,le=1440,strict=True)


class ScreenTime(Record):
    on:date
    total_minutes:int=Field(ge=0,le=1440,strict=True)
    pickups:int|None=Field(default=None,ge=0,le=100000,strict=True)
    notifications:int|None=Field(default=None,ge=0,le=1000000,strict=True)
    apps:list[AppTime]=Field(default_factory=list,max_length=50)
    provenance:Literal['self_reported','screenshot_transcribed']
    source_reference:str=Field(min_length=1,max_length=500)


SCHEMAS={'learning_book':Book,'learning_session':ReadingSession,
         'learning_review':ReadingReview,'screen_time':ScreenTime}


def _owned(session,settings,identity,kind=None):
    row=session.get(CoachAction,identity,populate_existing=True)
    if not row or row.user_id!=settings.user_id or row.action_type not in SCHEMAS or kind and row.action_type!=kind:
        raise ValueError('Personal record unavailable')
    from .chatgpt_gateway import unpack
    return row,unpack(row.proposal['ciphertext'],settings)


def validate(session,settings,kind,raw):
    require(session,settings,'explicit_logging')
    if kind not in SCHEMAS:raise ValueError('Unsupported personal record')
    p=SCHEMAS[kind].model_validate(raw).model_dump(mode='json',exclude_none=True)
    from json import dumps
    text=dumps(p,ensure_ascii=False)
    if len(text)>25000 or deterministic_privacy(text).value=='local_only':
        raise ValueError('Restricted or oversized record')
    if p.get('record_id'):
        row,_=_owned(session,settings,p['record_id'],kind)
        if row.proposal['revision']!=p['expected_revision']:raise ValueError('Record revision changed; refresh preview')
    today=utc_now().astimezone(ZoneInfo(settings.operational_timezone)).date().isoformat()
    if p.get('on','')>today:raise ValueError('Future observations cannot be recorded')
    if kind=='learning_session':
        _owned(session,settings,p['book_id'],'learning_book')
        if p.get('review_due','9999')<p['on']:raise ValueError('Review cannot precede reading')
        if p.get('completed_activity_id'):
            event=session.get(Event,p['completed_activity_id'],populate_existing=True)
            if not event or event.user_id!=settings.user_id or event.payload.get('pillar')!='learning' or event.payload.get('status')!='completed':
                raise ValueError('Link an existing owned completed Learning activity')
    if kind=='learning_review':
        _,source=_owned(session,settings,p['session_id'],'learning_session')
        if p['on']<source['on'] or p.get('next_review','9999')<p['on']:raise ValueError('Review dates are out of order')
    return p


def save(session,settings,kind,raw,source_id):
    lock_owner(session,settings.user_id)
    from .chatgpt_gateway import pack,unpack
    key='personal-module:'+source_id
    previous=session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,CoachAction.idempotency_key==key))
    fingerprint=canonical_hash({'kind':kind,'parameters':raw})
    if previous:
        if previous.proposal['fingerprint']!=fingerprint:raise ValueError('Submission ID reused')
        return unpack(previous.proposal['ciphertext'],settings)['receipt']
    p=validate(session,settings,kind,raw)
    # One effective Screen Time observation per owner/day. Corrections must name
    # that record and revision; distinct request IDs cannot silently duplicate it.
    if kind=='screen_time' and not p.get('record_id'):
        day_key='screen-day:'+p['on']
        existing=session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,CoachAction.idempotency_key==day_key))
        if existing:
            old=unpack(existing.proposal['ciphertext'],settings)
            fields=('on','total_minutes','pickups','notifications','apps')
            if all(old.get(k)==p.get(k) for k in fields):
                return {'type':'screen_time_saved','record_id':existing.action_id,'revision':existing.proposal['revision'],'state':'existing_receipt','new_xp':0,'new_activities':0,'notice':'Identical dated figures already recorded. Original provenance retained; no duplicate or correction.'}
            raise ValueError('Screen Time already exists for this date; preview a revision-aware correction')
    if p.get('record_id'):
        row,old=_owned(session,settings,p['record_id'],kind)
        if kind=='screen_time' and p['on']!=old['on']:raise ValueError('Screen Time correction cannot silently move dates')
        revision=row.proposal['revision']+1
        history=CoachAction(user_id=settings.user_id,action_type='personal_record_revision',status='completed',
            idempotency_key='personal-revision:'+row.action_id+':'+str(revision-1),
            proposal={'ciphertext':pack(old,settings),'record_id':row.action_id,'revision':revision-1})
        session.add(history)
    else:
        row=CoachAction(user_id=settings.user_id,action_type=kind,status='completed',
            idempotency_key='screen-day:'+p['on'] if kind=='screen_time' else 'personal-record:'+source_id,proposal={})
        session.add(row);session.flush();revision=1
    p.pop('record_id',None);p.pop('expected_revision',None)
    row.proposal={'revision':revision,'ciphertext':pack(p,settings)}
    session.flush()
    if unpack(row.proposal['ciphertext'],settings)!=p:raise ValueError('Personal record readback failed')
    receipt={'type':kind+'_saved','record_id':row.action_id,'revision':revision,'state':'canonical_saved',
        'new_xp':0,'new_activities':0,'obsidian_state':'not_requested',
        'notice':'Structured record saved and read back. No activity or XP created; link an existing completion separately.'}
    action=CoachAction(user_id=settings.user_id,action_type='personal_module_receipt',status='completed',idempotency_key=key,
        proposal={'fingerprint':fingerprint,'ciphertext':pack({'receipt':receipt},settings)})
    session.add(action);session.flush()
    return receipt


def read(session,settings,args):
    require(session,settings,'read_records')
    if set(args)-{'kind','record_id','limit','before'}:raise ValueError('Invalid personal record query')
    kind=args.get('kind');limit=args.get('limit',30)
    if kind not in SCHEMAS or type(limit)!=int or not 1<=limit<=50:raise ValueError('Invalid query bounds')
    if args.get('record_id'):
        row,data=_owned(session,settings,args['record_id'],kind);rows=[row]
    else:
        query=select(CoachAction).where(CoachAction.user_id==settings.user_id,CoachAction.action_type==kind)
        if args.get('before'):
            anchor,_=_owned(session,settings,args['before'],kind)
            query=query.where(or_(CoachAction.created_at<anchor.created_at,and_(CoachAction.created_at==anchor.created_at,CoachAction.action_id<anchor.action_id)))
        rows=list(session.scalars(query.order_by(CoachAction.created_at.desc(),CoachAction.action_id.desc()).limit(limit+1)))
    from .chatgpt_gateway import unpack
    result=[];size=0;last=None
    for row in rows[:limit]:
        p=unpack(row.proposal['ciphertext'],settings)
        if deterministic_privacy(__import__('json').dumps(p)).value=='local_only':continue
        encoded=__import__('json').dumps(p)
        if result and size+len(encoded)>60000:break
        result.append({'record_id':row.action_id,'revision':row.proposal['revision'],**p})
        size+=len(encoded);last=row.action_id
    return {'kind':kind,'records':result,'next_before':last if last and len(rows)>len(result) else None,
        'server_today':utc_now().astimezone(ZoneInfo(settings.operational_timezone)).date().isoformat(),
        'timezone':settings.operational_timezone,
        'scope':'owner_private_workspace','scoring':'Protocol evidence is not a validated comprehension score. No automatic XP.',
        'screen_time_limit':'Self-reported/transcribed observations, not an Apple import or proof of attention.'}
