"""Resolve quoted owner messages against retained originals, not quoted commands."""
import json,uuid
from datetime import datetime,timezone
from sqlalchemy import select
from ..models import Conversation,EncryptedEnvelope,JobRun
from ..privacy import deterministic_privacy
from .conversation_history import store_private_turn,decrypt_history
from .message_channel import channel,source_name,message_identity


def reference_id(settings,message_id):
    return str(uuid.uuid5(uuid.NAMESPACE_URL,f'{channel()}-message:{settings.user_id}:{message_id}'))


def remember(session,settings,message,source_id,text,occurred):
    mid=message.get('message_id')
    if type(mid) is not int or deterministic_privacy(text).value=='local_only':return
    if not session.scalar(select(Conversation.conversation_id).where(Conversation.user_id==settings.user_id,
        Conversation.source_event_id==source_id,Conversation.role=='source')):
        store_private_turn(session,settings,source_id,'source',text,occurred_at=occurred)
    key=reference_id(settings,mid);row=session.get(JobRun,key)
    detail={'owner':settings.user_id,'message_id':mid,'source_id':source_id,'occurred_at':occurred.isoformat()}
    quoted=message.get('reply_to_message') or {}
    if (quoted.get('from') or {}).get('id')==settings.telegram_allowed_user_id:
        detail['reply_to_owner_message_id']=quoted.get('message_id')
    if row:row.detail=detail
    else:session.add(JobRun(run_id=key,job_name=source_name('telegram_message_reference'),status='retained',detail=detail))
    session.flush()


def request_message(session,settings,source_id):
    """Reconstruct a reference from authenticated ingress metadata, not model text."""
    row=session.scalar(select(JobRun).where(JobRun.job_name==source_name('telegram_message_reference'),
        JobRun.detail['owner'].as_string()==settings.user_id,
        JobRun.detail['source_id'].as_string()==source_id).limit(1))
    if not row:return None
    message={'message_id':row.detail['message_id'],'from':{'id':settings.telegram_allowed_user_id}}
    if row.detail.get('reply_to_owner_message_id'):
        message['reply_to_message']={'message_id':row.detail['reply_to_owner_message_id'],
            'from':{'id':settings.telegram_allowed_user_id}}
    return message


def _text(session,settings,source_id):
    rows=session.scalars(select(Conversation).where(Conversation.user_id==settings.user_id,
        Conversation.source_event_id==source_id,Conversation.role.in_(['source','transcript','user']),
        Conversation.privacy_class!='local_only').order_by(Conversation.created_at.desc()).limit(6))
    for row in rows:
        try:value=decrypt_history(row.ciphertext,settings).decode() if row.ciphertext else row.content
        except (ValueError,UnicodeError):continue
        if value and deterministic_privacy(value).value!='local_only':return value
    return None


def resolve(session,settings,quoted):
    from .permissions import require
    require(session,settings,'read_records')
    if not quoted or (quoted.get('from') or {}).get('id')!=settings.telegram_allowed_user_id:return None
    mid=quoted.get('message_id')
    if type(mid) is not int:return None
    row=session.get(JobRun,reference_id(settings,mid))
    if row and row.detail.get('owner')==settings.user_id:
        value=_text(session,settings,row.detail['source_id'])
        if value:return {**row.detail,'text':value}
    # Compatibility for messages retained before references were introduced.
    # Never use caller-supplied quote text as the authoritative original.
    envelopes=session.scalars(select(EncryptedEnvelope).where(EncryptedEnvelope.user_id==settings.user_id,
        EncryptedEnvelope.source==source_name('telegram_inbound')).order_by(EncryptedEnvelope.received_at.desc()).limit(200))
    for envelope in envelopes:
        try:raw=json.loads(decrypt_history(envelope.ciphertext,settings))
        except (ValueError,UnicodeError):continue
        message=raw.get('message') or raw.get('edited_message') or {}
        if message.get('message_id')!=mid or (message.get('from') or {}).get('id')!=settings.telegram_allowed_user_id:continue
        source=message_identity(settings,raw['update_id'])
        value=message.get('text') or message.get('caption') or _text(session,settings,source)
        if not value or deterministic_privacy(value).value=='local_only':return None
        return {'owner':settings.user_id,'message_id':mid,'source_id':source,'text':value,
            'occurred_at':datetime.fromtimestamp(message['date'],timezone.utc).isoformat()}
    return None
