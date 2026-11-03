"""Durable encrypted Discord DM intake, reusing canonical approval processing."""
import base64
from datetime import datetime,timedelta,timezone
import hashlib
import json
import re
import uuid
from sqlalchemy import select
from ..models import EncryptedEnvelope,JobRun,utc_now
from .conversation_history import encrypt_history,decrypt_history,history_key_id
from .event_store import queue_projection
from .owner_lock import lock_owner


def normalize(settings,item,*,interaction=False):
    if settings.notification_channel!='discord':raise ValueError('Discord intake disabled')
    author=item.get('user' if interaction else 'author') or {}
    if ((item.get('guild_id') or '')!=settings.discord_guild_id or author.get('bot') or author.get('id')!=settings.discord_owner_id
            or item.get('channel_id')!=settings.discord_dm_channel_id):
        raise ValueError('Discord private owner mismatch')
    identity=item.get('id','')
    if not isinstance(identity,str) or not re.fullmatch(r'[0-9]{15,22}',identity):raise ValueError('Invalid Discord identity')
    actor=settings.telegram_allowed_user_id
    if actor is None:raise ValueError('Canonical owner identity unavailable')
    common={'from':{'id':actor},'chat':{'id':actor,'type':'private'}}
    if interaction:
        data=item.get('data') or {};message=item.get('message') or {}
        if item.get('type')!=3 or not re.fullmatch(r'an:[sd]:[a-f0-9]{32}',data.get('custom_id','')):
            raise ValueError('Unsupported Discord control')
        if message.get('channel_id')!=settings.discord_dm_channel_id or not str(message.get('id','')).isdigit():
            raise ValueError('Control message identity unavailable')
        result={'update_id':int(identity),'callback_query':{'id':identity,'from':{'id':actor},
            'data':data['custom_id'],'message':{**common,'message_id':int(message['id'])}}}
    else:
        occurred=datetime.fromisoformat(item['timestamp'].replace('Z','+00:00'))
        if occurred.tzinfo is None:raise ValueError('Aware message timestamp required')
        if settings.worker_jobs_not_before and occurred<settings.worker_jobs_not_before:
            return None
        if occurred>utc_now()+timedelta(minutes=5):raise ValueError('Future Discord message')
        content=item.get('content') or ''
        if not isinstance(content,str) or len(content)>32000:raise ValueError('Message exceeds supported bound')
        message={**common,'message_id':int(identity),'date':int(occurred.timestamp()),'text':content}
        reference=item.get('message_reference') or {}
        if reference.get('message_id'):
            if reference.get('channel_id',settings.discord_dm_channel_id)!=settings.discord_dm_channel_id:
                raise ValueError('Reply channel mismatch')
            message['reply_to_message']={'message_id':int(reference['message_id'])}
        audio=[a for a in item.get('attachments',[]) if (a.get('content_type') or '').startswith('audio/')]
        if len(audio)>1:raise ValueError('Send one voice note per message')
        if audio:
            a=audio[0]
            if not str(a.get('id','')).isdigit() or a.get('size',20_000_001)>20_000_000:
                raise ValueError('Invalid or oversized voice note')
            message['voice']={'file_id':f'discord:{settings.discord_dm_channel_id}:{identity}:{a["id"]}'}
        if item.get('attachments') and not audio and not content:
            message['unsupported_attachment']=True
        result={'update_id':int(identity),'message':message}
    result['transport']='discord'
    result['discord_provenance']={'owner_id':settings.discord_owner_id,'channel_id':settings.discord_dm_channel_id,
                                  'message_id':identity,'interaction':interaction,'guild_id':settings.discord_guild_id}
    return result


def enqueue(session,settings,item,*,interaction=False):
    normalized=normalize(settings,item,interaction=interaction)
    if normalized is None:return {'ignored':'before_activation'}
    lock_owner(session,settings.user_id)
    identity='discord:'+item['id'];run_id=str(uuid.uuid5(uuid.NAMESPACE_URL,settings.user_id+':'+identity))
    old=session.get(JobRun,run_id)
    if old:return {'accepted':True,'duplicate':True,'request_id':run_id}
    raw=json.dumps(normalized,sort_keys=True,separators=(',',':')).encode()
    from ..privacy import deterministic_privacy
    if deterministic_privacy((normalized.get('message') or {}).get('text','')).value=='local_only':
        from .restricted_intake import quarantine
        return quarantine(session,settings,identity,raw)
    digest=hashlib.sha256(raw).hexdigest()
    envelope=EncryptedEnvelope(user_id=settings.user_id,source='discord_inbound',source_event_id=identity,
        ciphertext=encrypt_history(raw,settings),checksum=digest,recipient_type='discord_ingress',
        key_id=history_key_id(settings),privacy_class='sensitive',status='inbound_queued',
        expires_at=utc_now()+timedelta(days=settings.envelope_retention_days))
    session.add(envelope);session.flush()
    job=queue_projection(session,event_id=None,user_id=settings.user_id,target='discord_inbound',job_type='incoming_update',
        payload={'envelope_id':envelope.envelope_id,'request_id':run_id,'request_hash':digest,'update_id':int(item['id'])},
        dedupe_key='discord-intake:'+settings.user_id+':'+item['id'])
    session.add(JobRun(run_id=run_id,job_name='discord_intake',status='queued',detail={
        'owner':settings.user_id,'message_id':item['id'],'request_hash':digest,'job_id':job.job_id}))
    session.commit()
    return {'accepted':True,'request_id':run_id}


async def process_incoming(session,settings,job):
    envelope=session.get(EncryptedEnvelope,job.payload['envelope_id'])
    if not envelope or envelope.user_id!=settings.user_id or job.user_id!=settings.user_id or envelope.source!='discord_inbound':
        raise ValueError('Discord envelope owner mismatch')
    raw=decrypt_history(envelope.ciphertext,settings)
    if hashlib.sha256(raw).hexdigest()!=job.payload['request_hash']:raise ValueError('Discord envelope integrity mismatch')
    normalized=json.loads(raw);provenance=normalized.get('discord_provenance') or {}
    if (normalized.get('transport')!='discord' or provenance.get('owner_id')!=settings.discord_owner_id
            or provenance.get('channel_id')!=settings.discord_dm_channel_id
            or provenance.get('guild_id','')!=settings.discord_guild_id):
        raise ValueError('Discord owner binding changed')
    from .discord_channel import verify_destination,api
    await verify_destination(settings)
    message=normalized.get('message') or {}
    quoted=message.get('reply_to_message') or {}
    if quoted.get('message_id'):
        # Resolve only the exact quoted message through authenticated Discord;
        # a quoted identity or caller-supplied text never authorizes a write.
        original=await api(settings,'GET',f'/channels/{settings.discord_dm_channel_id}/messages/{quoted["message_id"]}')
        if (original.get('author') or {}).get('id')==settings.discord_owner_id:
            quoted['from']={'id':settings.telegram_allowed_user_id}
            if any((a.get('content_type') or '').startswith('audio/') for a in original.get('attachments',[])):
                quoted['voice']={'verified_reference':True}
        raw=json.dumps(normalized,sort_keys=True,separators=(',',':')).encode()
    from .message_channel import using_channel
    from .telegram import process_telegram_update
    with using_channel('discord'):
        if (normalized.get('message') or {}).get('unsupported_attachment'):
            from .telegram_delivery import queue_private_reply
            queue_private_reply(session,settings,job.payload['request_id'],
                'I received an attachment, but have not read or saved its contents. Please review it in your ChatGPT Assistant before saving.')
            result={'attachment_review_required':True}
        else:result=await process_telegram_update(session,settings,raw)
    run=session.get(JobRun,job.payload['request_id'])
    run.status='completed';run.finished_at=utc_now();run.detail={**run.detail,'canonical_event_id':result.get('event_id')}
    envelope.status='inbound_processed'
    return result
