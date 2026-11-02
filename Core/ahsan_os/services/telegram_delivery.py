"""Durable encrypted replies and content-free delivery receipts."""
import base64
from ..crypto import encrypt_secret, decrypt_secret
from ..models import utc_now
from .conversation_history import history_key, encrypt_history, decrypt_history, history_key_id
from .event_store import queue_projection
from .connections import record_connection


def queue_private_reply(session,settings,source_event_id,text,event_id=None):
    ciphertext = encrypt_history(text.encode(),settings)
    return queue_projection(session,event_id=event_id,user_id=settings.user_id,target='telegram',job_type='encrypted_reply',
        payload={'chat_id':settings.telegram_allowed_user_id,'reply_ciphertext':base64.b64encode(ciphertext).decode(),
                 'reply_key_version':history_key_id(settings)},dedupe_key=f'telegram:{settings.user_id}:{source_event_id}:reply')


def reply_text(job,settings):
    if 'reply_ciphertext' in job.payload:
        return decrypt_history(base64.b64decode(job.payload['reply_ciphertext']),settings).decode()
    return job.payload['text']
