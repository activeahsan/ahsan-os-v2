"""Owner-scoped, bounded conversation history. Never infer orphan ownership."""
import base64
import hashlib
import hmac
from sqlalchemy import or_, select
from ..crypto import decrypt_secret, encrypt_secret
from ..models import Conversation, Event
from ..limits import ASSISTANT_HISTORY_LIMIT, ASSISTANT_HISTORY_MESSAGE_LIMIT, ASSISTANT_HISTORY_TOTAL_LIMIT


def _legacy_key(secret, purpose='conversation'):
    if not secret:raise ValueError('Conversation encryption unavailable')
    label=b'conversation-history-v1' if purpose=='conversation' else b'assistant-receipt-v1'
    return base64.urlsafe_b64encode(hmac.new(secret.encode(),label,hashlib.sha256).digest()).decode()


def _scoped_key(key, purpose):
    raw=base64.urlsafe_b64decode(key.encode())
    if len(raw)!=32:raise ValueError('Invalid conversation key')
    return base64.urlsafe_b64encode(hmac.new(raw,('ahsan-history-v2:'+purpose).encode(),hashlib.sha256).digest()).decode()


def encrypt_history(plaintext, settings, *, purpose='conversation'):
    key=settings.conversation_encryption_key
    if not key:
        return encrypt_secret(plaintext,_legacy_key(settings.core_service_secret,purpose))
    old=settings.conversation_legacy_keys.get(settings.conversation_encryption_key_id)
    if old and old!=key:raise ValueError('Do not reuse a conversation key ID')
    return (b'AOS2:'+settings.conversation_encryption_key_id.encode()+b'\x00'+
            encrypt_secret(plaintext,_scoped_key(key,purpose)))


def history_key_id(settings):
    return 'conversation-history-v2:'+settings.conversation_encryption_key_id if settings.conversation_encryption_key else 'conversation-history-v1'


def decrypt_history(ciphertext, settings, *, purpose='conversation'):
    if ciphertext.startswith(b'AOS2:'):
        header,body=ciphertext.split(b'\x00',1)
        identity=header[5:].decode('ascii')
        keys={**settings.conversation_legacy_keys}
        if settings.conversation_encryption_key:
            keys[settings.conversation_encryption_key_id]=settings.conversation_encryption_key
        if identity not in keys:raise ValueError('Conversation key unavailable')
        return decrypt_secret(body,_scoped_key(keys[identity],purpose))
    # Legacy ciphertext has no key ID. Keep read compatibility across a
    # controlled service-secret rotation; unknown keys never regenerate data.
    candidates=[_legacy_key(secret,purpose) for secret in [settings.core_service_secret,
        *settings.conversation_legacy_service_secrets] if secret]
    if purpose=='conversation':
        candidates += list(settings.conversation_legacy_keys.values())
        if settings.conversation_encryption_key:candidates.append(settings.conversation_encryption_key)
    for key in candidates:
        try:return decrypt_secret(ciphertext,key)
        except Exception:continue
    raise ValueError('Conversation key unavailable')


def owned_conversations(session, user_id, limit=20):
    return list(session.scalars(select(Conversation).outerjoin(Event, Conversation.event_id == Event.event_id)
        .where(or_(Conversation.user_id == user_id,
                   (Conversation.user_id.is_(None)) & (Event.user_id == user_id)),Conversation.role!='source')
        .order_by(Conversation.created_at.desc()).limit(min(40, limit))))


def history_messages(session, settings, *, private=False, limit=ASSISTANT_HISTORY_LIMIT):
    from .permissions import policy
    if not policy(session,settings).read_records:return []
    result = []
    for row in reversed(owned_conversations(session, settings.user_id, limit)):
        if row.role not in {'user', 'assistant'} or row.privacy_class == 'local_only':
            continue
        if row.ciphertext:
            if not private and row.privacy_class != 'non_sensitive':
                continue
            try:
                content = decrypt_history(row.ciphertext, settings).decode()
            except Exception:
                continue
        elif row.privacy_class == 'non_sensitive':
            content = row.content
        else:
            continue
        result.append({'role': row.role, 'content': content})
    # Drop whole exchanges, not the tail of a long check-in or an orphan reply.
    # Full originals remain encrypted and independently addressable by source ID.
    groups = []
    for message in result:
        if message['role'] == 'user':
            groups.append([message])
        elif groups:
            groups[-1].append(message)
    selected = []; size = 0
    bound = min(ASSISTANT_HISTORY_LIMIT, max(0, limit))
    for group in reversed(groups):
        amount = sum(len(m['content']) for m in group)
        if (any(not m['content'] or len(m['content']) > ASSISTANT_HISTORY_MESSAGE_LIMIT for m in group)
                or size + amount > ASSISTANT_HISTORY_TOTAL_LIMIT or len(selected) + len(group) > bound):
            break
        selected = group + selected; size += amount
    return selected


def history_key(settings):
    if not settings.core_service_secret:
        raise ValueError('Conversation encryption is unavailable')
    return base64.urlsafe_b64encode(hmac.new(settings.core_service_secret.encode(),b'conversation-history-v1',hashlib.sha256).digest()).decode()


def store_private_turn(session, settings, source_event_id, role, content, event_id=None,*,occurred_at=None):
    from ..privacy import deterministic_privacy
    event=session.get(Event,event_id) if event_id else None
    local_only=(event and event.privacy_class=='local_only') or deterministic_privacy(content).value=='local_only'
    if local_only:
        from .envelope_delivery import seal_for_delivery
        try:
            ciphertext,_,_=seal_for_delivery(content.encode(),settings,privacy_class='local_only')
        except (OSError,ValueError):
            return None  # Never fall back to a cloud-readable key.
    else:
        ciphertext=encrypt_history(content.encode(),settings)
    from .message_channel import source_name
    session.add(Conversation(user_id=settings.user_id, event_id=event_id, source=source_name('telegram'),
        source_event_id=source_event_id, role=role, content='', privacy_class='local_only' if local_only else 'sensitive',
        ciphertext=ciphertext,
        **({'created_at':occurred_at} if occurred_at is not None else {})))


def encrypt_legacy_turns(session,settings,limit=100):
    """Catch rows written by the old API during a rolling release."""
    from ..privacy import deterministic_privacy
    rows=session.scalars(select(Conversation).outerjoin(Event,Conversation.event_id==Event.event_id)
        .where(Conversation.content!='',or_(Conversation.user_id==settings.user_id,
            Conversation.user_id.is_(None) & (Event.user_id==settings.user_id)))
        .order_by(Conversation.created_at).with_for_update(of=Conversation,skip_locked=True).limit(limit))
    count=0
    for row in rows:
        row.user_id=settings.user_id
        local_only=row.privacy_class=='local_only' or deterministic_privacy(row.content).value=='local_only'
        if local_only:
            from .envelope_delivery import seal_for_delivery
            row.ciphertext,_,_=seal_for_delivery(row.content.encode(),settings,privacy_class='local_only')
        else:
            row.ciphertext=encrypt_history(row.content.encode(),settings)
        row.content='';row.privacy_class='local_only' if local_only else 'sensitive';count+=1
    session.flush();return count
