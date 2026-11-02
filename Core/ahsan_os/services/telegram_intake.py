"""Fast authenticated ingress. Private payloads never enter queue JSON or logs."""
import hashlib
import json
import uuid
from datetime import timedelta
from fastapi import HTTPException
from sqlalchemy import select,func
from ..crypto import encrypt_secret, decrypt_secret
from ..models import EncryptedEnvelope, JobRun, ProjectionOutbox, Event, DailyPulse, CoachAction, utc_now
from .conversation_history import history_key, encrypt_history, decrypt_history, history_key_id
from .event_store import queue_projection
from .owner_lock import lock_owner


def authenticated_update(raw, settings):
    if len(raw)>1_048_576:
        raise HTTPException(413,'Telegram update exceeds the supported size')
    try:
        update=json.loads(raw)
        if not isinstance(update,dict):raise ValueError()
        callback=update.get('callback_query')
        message=(callback.get('message') if isinstance(callback,dict) else None) or update.get('message') or update.get('edited_message')
        if not isinstance(message,dict):return None
        sender=((callback.get('from') if isinstance(callback,dict) else message.get('from')) or {}).get('id')
        chat=message.get('chat') or {}
        if (settings.telegram_allowed_user_id is None or sender!=settings.telegram_allowed_user_id or
                chat.get('id')!=sender or chat.get('type','private')!='private'):
            return None
        if type(update.get('update_id')) is not int:return None
        return update
    except (ValueError,TypeError,AttributeError,UnicodeDecodeError):
        raise HTTPException(400,'Invalid Telegram update') from None


def enqueue_update(session,settings,raw):
    update=authenticated_update(raw,settings)
    if not update:return {'ok':True,'ignored':True}
    lock_owner(session,settings.user_id)
    identity=f'{settings.user_id}:update:{update["update_id"]}'
    digest=hashlib.sha256(raw).hexdigest()
    run_id=str(uuid.uuid5(uuid.NAMESPACE_URL,'telegram-intake:'+identity))
    run=session.get(JobRun,run_id)
    if run:
        if run.detail['request_hash']!=digest:
            raise HTTPException(409,'Telegram update identity was reused with different content')
        return {'ok':True,'accepted':True,'duplicate':True,'request_id':run_id}
    from ..privacy import deterministic_privacy
    from ..schemas import PrivacyClass
    message = (update.get('callback_query') or {}).get('message') or update.get('message') or update.get('edited_message')
    if deterministic_privacy(message.get('text') or message.get('caption') or '') == PrivacyClass.LOCAL_ONLY:
        from .restricted_intake import quarantine
        result = quarantine(session, settings, identity, raw)
        session.add(JobRun(run_id=run_id, job_name='telegram_intake', status='completed',
            finished_at=utc_now(), detail={'owner': settings.user_id, 'update_id': update['update_id'],
                'request_hash': digest, 'disposition': 'local_only_excluded'}))
        session.commit()
        return {**result, 'accepted': True, 'request_id': run_id}
    envelope=EncryptedEnvelope(user_id=settings.user_id,source='telegram_inbound',source_event_id=identity,
        ciphertext=encrypt_history(raw,settings),checksum=digest,recipient_type='telegram_ingress',
        key_id=history_key_id(settings),privacy_class='sensitive',status='inbound_queued',
        expires_at=utc_now()+timedelta(days=settings.envelope_retention_days))
    session.add(envelope);session.flush()
    if message.get('text') and len(message['text']) >= 1000:
        from .telegram_delivery import queue_private_reply
        queue_private_reply(session,settings,identity+':message-received',
            'Your longer message reached me. I am checking it in parts; this acknowledgement does not mean any requested changes have been saved yet.')
    if message.get('voice'):
        from .voice_status import update as voice_update
        from .telegram_delivery import queue_private_reply
        voice_update(session,settings,message,identity,'queued')
        queue_private_reply(session,settings,identity+':voice-received',
            'Voice note received. I will transcribe it before checking or saving anything; I will tell you if that fails.')
    job=queue_projection(session,event_id=None,user_id=settings.user_id,target='telegram_inbound',job_type='incoming_update',
        payload={'envelope_id':envelope.envelope_id,'request_id':run_id,'request_hash':digest,'update_id':update['update_id']},
        dedupe_key='telegram-intake:'+identity)
    session.add(JobRun(run_id=run_id,job_name='telegram_intake',status='queued',
        detail={'owner':settings.user_id,'update_id':update['update_id'],'request_hash':digest,'job_id':job.job_id}))
    session.commit()  # ACK only after the ciphertext AND queue record are durable.
    return {'ok':True,'accepted':True,'request_id':run_id}


async def process_incoming(session,settings,job):
    from .telegram import process_telegram_update
    envelope=session.get(EncryptedEnvelope,job.payload['envelope_id'])
    if not envelope or envelope.user_id!=settings.user_id or job.user_id!=settings.user_id:
        raise ValueError('Incoming envelope is unavailable')
    raw=decrypt_history(envelope.ciphertext,settings)
    if hashlib.sha256(raw).hexdigest()!=job.payload['request_hash']:
        raise ValueError('Incoming envelope integrity mismatch')
    run=session.get(JobRun,job.payload['request_id'])
    run.status='processing';session.commit()
    result=await process_telegram_update(session,settings,raw)
    # Canonical receipt and outgoing delivery are separate from intake.
    run.status='completed';run.finished_at=utc_now()
    run.detail={**run.detail,'canonical_event_id':result.get('event_id')}
    envelope.status='inbound_processed'
    return result


def recovery_preview(session,settings):
    """Content-free inventory only. Never automatically replay historical actions."""
    requests=session.scalars(select(JobRun).where(JobRun.job_name.in_(['telegram_request','telegram_intake']),
        JobRun.status.in_(['failed','blocked']),JobRun.detail['owner'].as_string()==settings.user_id)
        .order_by(JobRun.started_at).limit(100))
    return [{'request_id':r.run_id,'update_id':r.detail.get('update_id'),'status':r.status,
        'category':r.detail.get('failure_category','processing_failed'),
        'received_at':r.started_at.isoformat(),'action':'review_before_replay',
        'job_id':r.detail.get('job_id'),
        'saved_effects':recovery_effects(session,settings,r.detail.get('update_id'))} for r in requests]


def recovery_effects(session,settings,update_id):
    """Content-free, source-linked review; never a claim about the whole workspace."""
    if type(update_id) is not int:return None
    source=f'{settings.user_id}:update:{update_id}'
    events=session.scalar(select(func.count()).select_from(Event).where(Event.user_id==settings.user_id,
        (Event.source_event_id==source) | Event.source_event_id.startswith(source+':',autoescape=True)))
    pulses=session.scalar(select(func.count()).select_from(DailyPulse).where(DailyPulse.user_id==settings.user_id,
        (DailyPulse.source_event_id==source) | DailyPulse.source_event_id.startswith(source+':',autoescape=True)))
    key='turn:'+hashlib.sha256((settings.user_id+':'+source).encode()).hexdigest()
    plan=session.scalar(select(CoachAction.action_id).where(CoachAction.user_id==settings.user_id,
        CoachAction.action_type=='telegram_turn_plan',CoachAction.idempotency_key==key))
    return {'source_linked_events':events,'source_linked_pulses':pulses,'persisted_turn_plan':bool(plan)}
