"""Device credentials are intentionally unusable on ordinary Core routes."""
import json
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session
from .database import get_session
from .settings import Settings, get_settings
from .security import require_bearer
from .vault_models import VaultDevice, VaultConflict, utc_now
from .services import cloud_vault as vault

router = APIRouter(prefix='/v1/vault')


def device(session: Session = Depends(get_session), authorization: str | None = Header(default=None),
           settings: Settings = Depends(get_settings)):
    try:
        return vault.authenticate_device(session, authorization, settings)
    except vault.VaultError as exc:
        raise HTTPException(exc.status, exc.code) from None


async def bounded_body(request: Request, model):
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > 2_100_000:
            raise HTTPException(413, 'Payload too large')
        chunks.append(chunk)
    try:
        return model.model_validate_json(b''.join(chunks))
    except (ValidationError, ValueError):
        raise HTTPException(422, 'Invalid request fields') from None


def run(session, call):
    try:
        result = call()
        session.commit()
        # Conflicts are durable, including encrypted local and immutable base.
        return JSONResponse(result, status_code=409) if result.get('status') == 'conflict' else result
    except vault.VaultError as exc:
        session.rollback()
        raise HTTPException(exc.status, exc.code) from None


@router.get('/admin/backup')
def backup(authorization: str | None = Header(default=None), session: Session = Depends(get_session),settings: Settings = Depends(get_settings)):
    require_bearer(settings.core_service_secret,authorization)
    if not settings.cloud_backup_encryption_key:
        raise HTTPException(503,'Cloud backup recovery key not configured')
    from .services.cloud_backup import snapshot,pack,restore_isolated,restore_postgres_isolated
    data=snapshot(session.get_bind());payload=pack(data,settings.cloud_backup_encryption_key)
    verified=restore_isolated(payload,settings.cloud_backup_encryption_key)
    if session.get_bind().dialect.name=='postgresql':
        verified=restore_postgres_isolated(payload,settings.cloud_backup_encryption_key,session.get_bind())
    return Response(payload,media_type='application/octet-stream',headers={
        'Content-Disposition':'attachment; filename="ahsanos-cloud.aosvaultbak"',
        'X-Restore-Verified-Tables':str(verified['verified_tables']),
        'X-Restore-Backend':verified.get('restore_backend','sqlite_isolated')})


@router.post('/admin/backup/verify-drive')
def verify_drive(authorization: str | None = Header(default=None),session: Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    require_bearer(settings.core_service_secret,authorization)
    if not settings.cloud_backup_encryption_key:
        raise HTTPException(503,'Cloud backup recovery key not configured')
    from .services.cloud_backup import verify_drive_backup
    try:
        result=verify_drive_backup(session,settings)
        session.commit()
        return result
    except Exception:
        session.rollback()
        raise HTTPException(503,'Backup verification unavailable; check Google authorization and retry') from None


@router.get('/admin/status')
def owner_status(authorization: str | None = Header(default=None),session: Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    require_bearer(settings.core_service_secret,authorization)
    from .vault_models import CloudVault
    owner=session.scalar(select(CloudVault).where(CloudVault.user_id==settings.user_id))
    return {'enabled':settings.cloud_vault_enabled,'cloud_writer_enabled':settings.cloud_vault_materialization_enabled,
        'backups_enabled':settings.cloud_backup_enabled,'stored_bytes':owner.stored_bytes if owner else 0,
        'cursor':owner.sequence if owner else 0,
        'devices':[{'device_id':d.device_id,'label':d.label,'revoked':bool(d.revoked_at),'last_seen_at':d.last_seen_at.isoformat() if d.last_seen_at else None,
            'acknowledged_cursor':d.acknowledged_cursor} for d in session.scalars(select(VaultDevice).where(VaultDevice.vault_id==owner.vault_id))] if owner else []}


def connector_package():
    """Fixed code-only bootstrap: never include local notes, settings or keys."""
    import io,zipfile
    from pathlib import Path
    source=Path(__file__).resolve().parents[1]/'integrations'/'obsidian-sync'
    output=io.BytesIO()
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as package:
        for name in ('main.js','manifest.json','styles.css'):
            package.writestr('Ahsan OS V2/.obsidian/plugins/ahsan-os-sync/'+name,(source/name).read_bytes())
    return output.getvalue()


@router.post('/admin/index/rebuild')
def rebuild_index(authorization: str | None=Header(default=None),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    require_bearer(settings.core_service_secret,authorization)
    from .services.private_memory import private_memory_available
    from .services.event_store import queue_projection
    from .vault_models import VaultDocument
    import hashlib
    if not private_memory_available(settings):raise HTTPException(503,'Private recall is not configured')
    owner=vault.owner_vault(session,settings.user_id,settings)
    version=hashlib.sha256(settings.private_index_encryption_key.encode()).hexdigest()[:16]
    count=0
    for doc in session.scalars(select(VaultDocument).where(VaultDocument.vault_id==owner.vault_id)):
        queue_projection(session,event_id=None,user_id=settings.user_id,target='vault_index',job_type='vault_index',
            payload={'document_id':doc.document_id},
            dedupe_key=f'vault-recall-backfill:{version}:{doc.document_id}:{doc.revision}')
        count+=1
    session.commit()
    return {'documents_submitted':count,'eligibility_checked_by_worker':True}


@router.post('/admin/materialization/check')
def materialization_check(authorization: str | None=Header(default=None),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    require_bearer(settings.core_service_secret,authorization)
    from .services.vault_processing import materialize
    return run(session,lambda:materialize(session,settings,'synthetic-cloud-writer-check-v1',[
        ('90 System/Cloud Writer Check.md','synthetic-cloud-writer-check',
         'Cloud renderer connection test only. Not a personal activity, achievement, or coaching observation.')]))


@router.post('/admin/reconcile-generated')
async def reconcile_generated(request:Request,authorization:str|None=Header(default=None),
        session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    require_bearer(settings.core_service_secret,authorization)
    from .services.vault_cutover import GeneratedMerge,reconcile_generated as preserve
    payload=await bounded_body(request,GeneratedMerge)
    return run(session,lambda:preserve(session,settings,payload))


class WriterHandoff(BaseModel):
    model_config=ConfigDict(extra='forbid')
    operation_id:str=Field(min_length=8,max_length=128,pattern=r'^[A-Za-z0-9:_-]+$')
    confirmed:bool=False


@router.post('/admin/writer-handoff')
async def writer_handoff(request:Request,authorization:str|None=Header(default=None),
        session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    require_bearer(settings.core_service_secret,authorization)
    payload=await bounded_body(request,WriterHandoff)
    if not payload.confirmed:raise HTTPException(409,'Confirmation required')
    if not settings.cloud_vault_materialization_enabled:raise HTTPException(503,'Cloud writer is not active')
    from .services.event_store import queue_projection
    from .services.owner_lock import lock_owner
    lock_owner(session,settings.user_id)
    row=queue_projection(session,event_id=None,user_id=settings.user_id,target='obsidian',job_type='cloud_writer_handoff',
        payload={'verified_at':utc_now().isoformat()},dedupe_key=settings.user_id+':writer-handoff:'+payload.operation_id)
    session.commit()
    return {'status':'queued','job_id':row.job_id,'personal_activity_created':False}


@router.get('/admin/writer-handoff/{job_id}')
def writer_handoff_status(job_id:str,authorization:str|None=Header(default=None),
        session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    require_bearer(settings.core_service_secret,authorization)
    from .models import ProjectionOutbox
    from .vault_models import VaultMaterialization
    row=session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.job_id==job_id,
        ProjectionOutbox.user_id==settings.user_id,ProjectionOutbox.job_type=='cloud_writer_handoff'))
    if row is None:raise HTTPException(404,'Handoff receipt not found')
    receipt=session.scalar(select(VaultMaterialization).where(
        VaultMaterialization.source_key==settings.user_id+':writer-handoff:'+row.job_id))
    return {'job_status':row.status,'attempts':row.attempts,
        'online_receipt':receipt.result if receipt else None,'error_category':row.last_error}


@router.post('/admin/connector/send')
async def send_connector(authorization: str | None=Header(default=None),settings:Settings=Depends(get_settings)):
    require_bearer(settings.core_service_secret,authorization)
    from .services.telegram import telegram_token
    import httpx
    token=telegram_token(settings)
    if not token or not settings.telegram_allowed_user_id:
        raise HTTPException(503,'Owner Telegram connection unavailable')
    try:
        payload=connector_package()
        async with httpx.AsyncClient(timeout=40) as client:
            response=await client.post('https://api.telegram.org/bot'+token+'/sendDocument',
                data={'chat_id':str(settings.telegram_allowed_user_id),
                    'caption':'Ahsan OS Sync connector: code only, no notes or credentials. Save this ZIP to Files on your iPhone. Do not replace or delete your vault; check the extracted folders before installing.'},
                files={'document':('Ahsan OS V2 - Connector Only.zip',payload,'application/zip')})
            if response.status_code!=200 or not response.json().get('ok'):
                raise ValueError('Delivery unavailable')
        return {'sent':True,'contains_notes':False,'contains_credentials':False}
    except Exception:
        raise HTTPException(503,'Connector delivery unavailable; no vault changes made') from None


@router.get('/admin/legacy-envelopes')
def legacy_envelopes(authorization: str | None=Header(default=None),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    require_bearer(settings.core_service_secret,authorization)
    import base64
    from .models import EncryptedEnvelope
    rows=session.scalars(select(EncryptedEnvelope).where(EncryptedEnvelope.user_id==settings.user_id,
        EncryptedEnvelope.recipient_type=='windows',EncryptedEnvelope.status.in_(['awaiting_windows','awaiting_windows_reply_delivered']))
        .order_by(EncryptedEnvelope.received_at).limit(100))
    return {'envelopes':[{'envelope_id':r.envelope_id,'checksum':r.checksum,'ciphertext_b64':base64.b64encode(r.ciphertext).decode()} for r in rows]}


class EnvelopeMigration(BaseModel):
    model_config=ConfigDict(extra='forbid')
    envelope_id:str=Field(min_length=36,max_length=36)
    checksum:str=Field(min_length=64,max_length=64)
    ciphertext_b64:str=Field(max_length=2_000_000)
    key_id:str=Field(max_length=64)


@router.post('/admin/migrate-envelope')
async def migrate_envelope(request:Request,authorization:str|None=Header(default=None),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    require_bearer(settings.core_service_secret,authorization)
    payload=await bounded_body(request,EnvelopeMigration)
    def apply():
        import base64,hashlib,hmac
        from .crypto import unseal
        from .models import EncryptedEnvelope,ProjectionOutbox,CoachAction
        from .vault_models import VaultMaterialization
        from .services.vault_processing import materialize
        from .obsidian import envelope_section
        owner=vault.owner_vault(session,settings.user_id,settings)
        receipt=session.scalar(select(VaultMaterialization).where(VaultMaterialization.source_key==settings.user_id+':envelope:'+payload.envelope_id))
        if receipt:return receipt.result
        envelope=session.scalar(select(EncryptedEnvelope).where(EncryptedEnvelope.envelope_id==payload.envelope_id,
            EncryptedEnvelope.user_id==settings.user_id).with_for_update())
        if envelope is None:raise vault.VaultError('legacy_envelope_not_found',404)
        if envelope.recipient_type!='windows' or envelope.status not in ('awaiting_windows','awaiting_windows_reply_delivered'):
            raise vault.VaultError('legacy_envelope_not_eligible')
        if payload.key_id!=settings.cloud_vault_key_id or not settings.cloud_vault_private_key:
            raise vault.VaultError('cloud_recipient_key_unavailable',503)
        if not hmac.compare_digest(envelope.checksum,payload.checksum):raise vault.VaultError('envelope_integrity_failure')
        try:plaintext=unseal(base64.b64decode(payload.ciphertext_b64,validate=True),settings.cloud_vault_private_key)
        except Exception:raise vault.VaultError('envelope_integrity_failure',422) from None
        if not hmac.compare_digest(hashlib.sha256(plaintext).hexdigest(),envelope.checksum):raise vault.VaultError('envelope_integrity_failure')
        linked=list(session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.target=='obsidian',
            ProjectionOutbox.payload['envelope_id'].as_string()==envelope.envelope_id)))
        if envelope.source=='telegram_obsidian_write' and not linked:
            raise vault.VaultError('write_not_confirmed')
        if envelope.source=='telegram' and envelope.status!='awaiting_windows_reply_delivered':
            raise vault.VaultError('telegram_reply_not_delivered')
        result=materialize(session,settings,'envelope:'+envelope.envelope_id,[envelope_section({
            'envelope_id':envelope.envelope_id,'source':envelope.source,'source_event_id':envelope.source_event_id,
            'privacy_class':envelope.privacy_class},plaintext)])
        for job in linked:
            job.status='completed';job.completed_at=utc_now()
        session.delete(envelope)
        return result
    return run(session,apply)


class PairRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    code: str = Field(min_length=32, max_length=32, pattern=r'^[a-f0-9]+$')
    label: str = Field(min_length=1, max_length=64, pattern=r'^[A-Za-z0-9 _-]+$')


@router.post('/pair/redeem')
async def redeem(request: Request, session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    payload = await bounded_body(request, PairRequest)
    return run(session, lambda: vault.redeem_pairing(session, payload.code, payload.label, settings))


@router.post('/admin/pair')
def pair(authorization: str | None = Header(default=None), session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    require_bearer(settings.core_service_secret, authorization)
    return run(session, lambda: vault.new_pairing(session, settings.user_id, settings))


@router.post('/admin/devices/{device_id}/revoke')
def revoke(device_id: str, authorization: str | None = Header(default=None), session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    require_bearer(settings.core_service_secret, authorization)
    def apply():
        owner = vault.owner_vault(session, settings.user_id, settings)
        row = session.scalar(select(VaultDevice).where(VaultDevice.device_id == device_id, VaultDevice.vault_id == owner.vault_id))
        if row is None:
            raise vault.VaultError('device_not_found', 404)
        row.revoked_at = utc_now()
        return {'status': 'revoked'}
    return run(session, apply)


@router.get('/manifest')
@router.get('/changes')
def manifest(cursor: int = Query(default=0, ge=0), limit: int = Query(default=100, ge=1, le=100),
             current: VaultDevice = Depends(device), session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    return run(session, lambda: vault.changes(session, current.vault_id, cursor, settings, limit))


@router.get('/documents/{document_id}')
def document(document_id: str, revision: int | None = Query(default=None, ge=1), current: VaultDevice = Depends(device),
             session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    return run(session, lambda: vault.read_document(session, current.vault_id, document_id, settings, revision))


@router.post('/operations')
async def operation(request: Request, current: VaultDevice = Depends(device), session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    payload = await bounded_body(request, vault.Mutation)
    def apply():
        from .services.permissions import require
        require(session, settings, 'note_changes')
        result = vault.mutate(session, current.vault_id, current.device_id, payload, settings)
        # Keep registered journal recall aligned with the approved component
        # revision, instead of indexing it only as an unrelated ordinary note.
        if payload.document_id and result.get('status')=='synced':
            from .services.accountability import private_rows, body
            from .services.journals import _index
            for row in private_rows(session, settings, 'journal_record'):
                data = body(row, settings)
                for component, identity in data['documents'].items():
                    if identity == payload.document_id:
                        _index(session, settings, row.action_id, data['on'], component, result)
        return result
    return run(session, apply)


@router.post('/admin/import')
async def import_note(request: Request, authorization: str | None = Header(default=None), session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    require_bearer(settings.core_service_secret, authorization)
    payload = await bounded_body(request, vault.Mutation)
    if payload.kind != 'create':
        raise HTTPException(422, 'Import creates notes only; reconcile changes explicitly')
    def apply():
        owner = vault.owner_vault(session, settings.user_id, settings)
        return vault.mutate(session, owner.vault_id, 'migration', payload, settings, source='migration')
    return run(session, apply)


@router.get('/conflicts')
def conflicts(current: VaultDevice = Depends(device), session: Session = Depends(get_session)):
    rows = session.scalars(select(VaultConflict).where(VaultConflict.vault_id == current.vault_id,
        VaultConflict.resolved_at.is_(None)).order_by(VaultConflict.created_at).limit(100))
    return {'conflicts': [{'conflict_id': r.conflict_id, 'document_id': r.document_id,
        'base_revision': r.base_revision, 'remote_revision': r.remote_revision} for r in rows]}


@router.get('/conflicts/{conflict_id}')
def conflict(conflict_id: str, current: VaultDevice = Depends(device), session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    return run(session, lambda: vault.inspect_conflict(session, current.vault_id, conflict_id, settings))


class StatusRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    cursor: int = Field(ge=0)


@router.get('/status')
def device_status(current:VaultDevice=Depends(device),session:Session=Depends(get_session)):
    from sqlalchemy import func
    from .models import ProjectionOutbox
    from .vault_models import VaultDocument
    query=select(func.count()).select_from(ProjectionOutbox).join(VaultDocument,
        ProjectionOutbox.payload['document_id'].as_string()==VaultDocument.document_id).where(
            VaultDocument.vault_id==current.vault_id,ProjectionOutbox.target=='vault_index',ProjectionOutbox.status!='completed')
    count=session.scalar(query) or 0
    owner=vault.lock_vault(session,current.vault_id)
    session.commit()
    return {'cursor':owner.sequence,'acknowledged_cursor':current.acknowledged_cursor,
        'pending_index_jobs':count,'status':'indexing_pending' if count else 'synced'}


@router.post('/status')
async def sync_status(request: Request, current: VaultDevice = Depends(device), session: Session = Depends(get_session)):
    payload = await bounded_body(request, StatusRequest)
    owner = vault.lock_vault(session, current.vault_id)
    if payload.cursor > owner.sequence:
        raise HTTPException(422, 'Invalid cursor')
    current.acknowledged_cursor = max(current.acknowledged_cursor, payload.cursor)
    session.commit()
    return {'status': 'synced', 'acknowledged_cursor': current.acknowledged_cursor}
