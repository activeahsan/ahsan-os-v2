"""Approved encrypted cloud photo uploads. No public URLs, model or device sync."""
import hashlib
import hmac
import json
import secrets
from datetime import timedelta
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from ..models import utc_now
from ..vault_models import JournalAttachment
from ..crypto import encrypt_secret,decrypt_secret
from ..operational_time import ensure_aware
from .cloud_vault import owner_vault,_quota,require_enabled
from .journals import registry
from .permissions import require,policy_fingerprint
from .owner_lock import lock_owner

MAX_BYTES=5*1024*1024


class Reserve(BaseModel):
    model_config=ConfigDict(extra='forbid')
    journal_id:str=Field(min_length=1,max_length=36)
    filename:str=Field(min_length=1,max_length=200)
    media_type:str=Field(pattern=r'^image/(jpeg|png|webp)$')
    byte_count:int=Field(ge=1,le=MAX_BYTES,strict=True)
    sha256:str=Field(pattern=r'^[a-f0-9]{64}$')

    @field_validator('filename')
    @classmethod
    def filename_only(cls,value):
        if any(c in value for c in '/\\\x00:') or any(ord(c)<32 for c in value) or value in {'.','..'}:
            raise ValueError('Use a filename, not a path')
        return value


def validate(session,settings,raw):
    require(session,settings,'note_changes')
    p=Reserve.model_validate(raw).model_dump()
    registry(session,settings,p['journal_id'])
    require_enabled(settings)
    return p


def _content_key(settings,sha):
    # The stored key cannot be used as a cross-owner photo fingerprint.
    return hmac.new(settings.cloud_vault_encryption_key.encode(),(settings.user_id+':'+sha).encode(),hashlib.sha256).hexdigest()


def _metadata(row,settings):
    return json.loads(decrypt_secret(row.metadata_ciphertext,settings.cloud_vault_encryption_key))


def _owned(session,settings,identity):
    row=session.get(JournalAttachment,identity,populate_existing=True)
    if not row or row.user_id!=settings.user_id:raise ValueError('Attachment unavailable')
    registry(session,settings,row.journal_id)
    return row


def reserve(session,settings,raw,source_id):
    lock_owner(session,settings.user_id)
    p=validate(session,settings,raw)
    existing=session.scalar(select(JournalAttachment).where(JournalAttachment.user_id==settings.user_id,
        JournalAttachment.journal_id==p['journal_id'],JournalAttachment.content_hmac==_content_key(settings,p['sha256'])))
    if existing and existing.state=='saved_online':return receipt(existing,settings)
    if existing:
        if _metadata(existing,settings)!=p:raise ValueError('An identical photo has different approved metadata; review the original reservation')
        # This method runs only after a new exact owner-confirmed preview. Renew
        # the SAME reservation identity so a lost browser session can recover;
        # the outer action receipt makes retries of an old confirmation stable.
    token=secrets.token_urlsafe(32)
    if existing:
        row=existing;row.token_hash=hashlib.sha256(token.encode()).hexdigest()
        row.policy_fingerprint=policy_fingerprint(session,settings);row.expires_at=utc_now()+timedelta(minutes=30)
    else:
        metadata=encrypt_secret(json.dumps(p).encode(),settings.cloud_vault_encryption_key)
        vault=owner_vault(session,settings.user_id,settings);_quota(vault,len(metadata),settings)
        row=JournalAttachment(user_id=settings.user_id,journal_id=p['journal_id'],
            content_hmac=_content_key(settings,p['sha256']),metadata_ciphertext=metadata,
            state='awaiting_upload',byte_count=len(metadata),token_hash=hashlib.sha256(token.encode()).hexdigest(),
            policy_fingerprint=policy_fingerprint(session,settings),expires_at=utc_now()+timedelta(minutes=30))
        vault.stored_bytes+=len(metadata);session.add(row)
    session.flush()
    return {'type':'attachment_reserved','attachment_id':row.attachment_id,'state':'awaiting_upload',
        'upload_token':token,'upload_path':'/v1/journal-attachments/'+row.attachment_id+'/content',
        'expires_at':row.expires_at.isoformat(),'notice':'Reservation only. Original photo is not saved; send the exact approved bytes before expiry. No device photo sync.'}


def receipt(row,settings):
    p=_metadata(row,settings)
    return {'type':'journal_attachment','attachment_id':row.attachment_id,'journal_id':row.journal_id,
        'filename':p['filename'],'sha256':p['sha256'],'media_type':p['media_type'],'byte_count':p['byte_count'],
        'state':row.state,'device_state':'photo_sync_not_supported','new_xp':0,
        'notice':'Original metadata remains inside encrypted bytes. No public link or model processing.'}


def _matches_type(data,kind):
    return ((kind=='image/jpeg' and data.startswith(b'\xff\xd8\xff') and data.endswith(b'\xff\xd9')) or
            (kind=='image/png' and data.startswith(b'\x89PNG\r\n\x1a\n')) or
            (kind=='image/webp' and data.startswith(b'RIFF') and data[8:12]==b'WEBP'))


def upload(session,settings,identity,token,data):
    require(session,settings,'note_changes');lock_owner(session,settings.user_id)
    row=_owned(session,settings,identity);p=_metadata(row,settings)
    if not hmac.compare_digest(row.token_hash,hashlib.sha256(token.encode()).hexdigest()):raise ValueError('Upload authorization unavailable')
    if row.policy_fingerprint!=policy_fingerprint(session,settings):raise ValueError('Upload permissions changed')
    if not 0<len(data)<=MAX_BYTES or len(data)!=p['byte_count'] or hashlib.sha256(data).hexdigest()!=p['sha256']:
        raise ValueError('Upload bytes differ from the approved photo')
    if not _matches_type(data,p['media_type']):raise ValueError('Unsupported photo bytes')
    if row.state=='saved_online':
        if decrypt_secret(row.ciphertext,settings.cloud_vault_encryption_key)!=data:raise ValueError('Stored photo integrity failure')
        return receipt(row,settings)
    if ensure_aware(row.expires_at)<ensure_aware(utc_now()):raise ValueError('Upload reservation expired; request a reviewed renewal')
    vault=owner_vault(session,settings.user_id,settings)
    encrypted=encrypt_secret(data,settings.cloud_vault_encryption_key)
    _quota(vault,len(encrypted),settings)
    row.ciphertext=encrypted;row.byte_count=len(encrypted)+len(row.metadata_ciphertext)
    vault.stored_bytes+=len(encrypted);row.state='saved_online';session.flush()
    if decrypt_secret(row.ciphertext,settings.cloud_vault_encryption_key)!=data:raise ValueError('Photo readback failed')
    return receipt(row,settings)


def download(session,settings,identity):
    require(session,settings,'read_records')
    row=_owned(session,settings,identity)
    if row.state!='saved_online':raise ValueError('Photo has not been saved')
    p=_metadata(row,settings);data=decrypt_secret(row.ciphertext,settings.cloud_vault_encryption_key)
    if len(data)!=p['byte_count'] or hashlib.sha256(data).hexdigest()!=p['sha256']:raise ValueError('Photo integrity failure')
    return data,p


def listing(session,settings,journal_id):
    require(session,settings,'read_records');registry(session,settings,journal_id)
    rows=list(session.scalars(select(JournalAttachment).where(JournalAttachment.user_id==settings.user_id,
        JournalAttachment.journal_id==journal_id).order_by(JournalAttachment.created_at.desc()).limit(101)))
    return {'attachments':[receipt(row,settings) for row in rows[:100]],'truncated':len(rows)>100,
        'device_state':'photo_sync_not_supported','maximum_photo_bytes':MAX_BYTES}
