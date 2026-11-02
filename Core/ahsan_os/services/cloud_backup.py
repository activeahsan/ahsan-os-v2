"""In-memory encrypted logical backups with independent isolated restoration.

Keys are supplied by the environment, never included in the snapshot. This is
an application-schema backup, not a substitute for PostgreSQL PITR.
"""
import base64
import hashlib
import json
import zlib
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from sqlalchemy import MetaData, Table, Column, String, select, create_engine, func
from ..database import Base
from .. import models as _models  # noqa: F401 -- standalone recovery registers the entire schema
from ..crypto import encrypt_secret, decrypt_secret

MAGIC = b'AHSAN-CLOUD-VAULT-BACKUP-1\0'


def encode(value):
    # All column values are tagged; JSON dictionaries cannot impersonate tags.
    if isinstance(value,datetime):
        aware = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
        return ['datetime',aware.isoformat()]
    if isinstance(value,date): return ['date',value.isoformat()]
    if isinstance(value,Decimal): return ['decimal',str(value)]
    if isinstance(value,(bytes,memoryview)): return ['bytes',base64.b64encode(bytes(value)).decode()]
    return ['json',value]


def decode(tag):
    kind, value = tag
    if kind == 'datetime': return datetime.fromisoformat(value)
    if kind == 'date': return date.fromisoformat(value)
    if kind == 'decimal': return Decimal(value)
    if kind == 'bytes': return base64.b64decode(value,validate=True)
    if kind == 'json': return value
    raise ValueError('Unsupported backup format')


def snapshot(engine):
    with engine.connect() as conn:
        if engine.dialect.name == 'postgresql':
            conn = conn.execution_options(isolation_level='REPEATABLE READ')
        with conn.begin():
            metadata = MetaData()
            metadata.reflect(conn)
            tables = {}
            for table in metadata.sorted_tables:
                query = select(table).order_by(*table.primary_key.columns)
                tables[table.name] = [{k:encode(v) for k,v in row.items()} for row in conn.execute(query).mappings()]
            return {'format':1,'tables':tables}


def pack(data,key):
    raw = json.dumps(data,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()
    return MAGIC + encrypt_secret(zlib.compress(raw,6),key)


def unpack(payload,key):
    if not payload.startswith(MAGIC): raise ValueError('Unsupported backup format')
    raw = decrypt_secret(payload[len(MAGIC):],key)
    decoder = zlib.decompressobj()
    data = decoder.decompress(raw,512*1024*1024+1)
    if len(data)>512*1024*1024 or not decoder.eof: raise ValueError('Backup too large or truncated')
    result = json.loads(data)
    if result.get('format') != 1: raise ValueError('Unsupported backup version')
    return result


def restore_isolated(payload,key):
    """Never accepts a production destination. Secrets/notes remain in memory."""
    from .stream_backup import MAGIC as STREAM_MAGIC,restore_verify
    if payload.startswith(STREAM_MAGIC):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory(prefix='ahsan-encrypted-restore-') as folder:
            path=Path(folder)/'encrypted.aosvaultbak';path.write_bytes(payload)
            return restore_verify(path,key)
    data = unpack(payload,key)
    metadata = MetaData()
    for table in Base.metadata.sorted_tables: table.to_metadata(metadata)
    Table('alembic_version',metadata,Column('version_num',String(32),primary_key=True))
    if not set(data['tables']) <= set(metadata.tables): raise ValueError('Unknown backup tables')
    engine = create_engine('sqlite+pysqlite:///:memory:',hide_parameters=True)
    try:
        metadata.create_all(engine)
        with engine.begin() as conn:
            conn.exec_driver_sql('PRAGMA foreign_keys=ON')
            for table in metadata.sorted_tables:
                rows = data['tables'].get(table.name,[])
                if rows: conn.execute(table.insert(),[{k:decode(v) for k,v in r.items()} for r in rows])
            for name,rows in data['tables'].items():
                table=metadata.tables[name]
                restored=[{k:encode(v) for k,v in r.items()} for r in conn.execute(select(table).order_by(*table.primary_key.columns)).mappings()]
                if restored != rows: raise ValueError('Backup restoration mismatch')
        return {'verified_tables':len(data['tables']),'verified_rows':sum(map(len,data['tables'].values()))}
    finally:
        engine.dispose()


def restore_postgres_isolated(payload,key,engine):
    """Restore into a brand-new schema and roll back the entire test.

    No production table is modified. PostgreSQL rolls back the schema itself,
    so crashes do not leave a second lasting copy of private records.
    """
    if engine.dialect.name!='postgresql':raise ValueError('PostgreSQL restore verification requires PostgreSQL')
    from .stream_backup import MAGIC as STREAM_MAGIC,restore_verify
    if payload.startswith(STREAM_MAGIC):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory(prefix='ahsan-encrypted-restore-') as folder:
            path=Path(folder)/'encrypted.aosvaultbak';path.write_bytes(payload)
            return restore_verify(path,key,engine)
    data=unpack(payload,key)
    schema='ahsan_restore_'+uuid.uuid4().hex
    metadata=MetaData()
    for table in Base.metadata.sorted_tables:table.to_metadata(metadata,schema=schema)
    Table('alembic_version',metadata,Column('version_num',String(32),primary_key=True),schema=schema)
    if not set(data['tables']) <= {t.name for t in metadata.tables.values()}:raise ValueError('Unknown backup tables')
    with engine.connect() as conn:
        transaction=conn.begin()
        try:
            # Only this generated identifier is interpolated, never user text.
            if not schema.startswith('ahsan_restore_') or len(schema)!=46:raise ValueError('Invalid restore schema')
            conn.exec_driver_sql('CREATE SCHEMA "'+schema+'"')
            metadata.create_all(conn)
            for table in metadata.sorted_tables:
                rows=data['tables'].get(table.name,[])
                if rows:conn.execute(table.insert(),[{k:decode(v) for k,v in r.items()} for r in rows])
                restored=[{k:encode(v) for k,v in r.items()} for r in conn.execute(select(table).order_by(*table.primary_key.columns)).mappings()]
                if restored!=rows:raise ValueError('PostgreSQL restore mismatch')
            return {'verified_tables':len(data['tables']),'verified_rows':sum(map(len,data['tables'].values())),
                'restore_backend':'postgresql_transactional_schema'}
        finally:
            transaction.rollback()


def verify_drive_backup(session,settings):
    """Explicit pre-cutover check; no feature activation or retention pruning."""
    from ..connectors.google import upload_encrypted_backup,download_encrypted_backup
    if not settings.cloud_backup_encryption_key:
        raise ValueError('Backup recovery key not configured')
    payload=pack(snapshot(session.get_bind()),settings.cloud_backup_encryption_key)
    verified=restore_isolated(payload,settings.cloud_backup_encryption_key)
    if session.get_bind().dialect.name=='postgresql':
        verified=restore_postgres_isolated(payload,settings.cloud_backup_encryption_key,session.get_bind())
    digest=hashlib.sha256(payload).hexdigest()
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    uploaded=upload_encrypted_backup(session,settings,
        filename=f'ahsanos-cloud-cutover-check-{stamp}.aosvaultbak',tier='daily',
        sha256_hex=digest,payload=payload,include_file_id=True,defer_retention=True)
    downloaded=download_encrypted_backup(session,settings,uploaded['file_id'])
    if hashlib.sha256(downloaded).hexdigest()!=digest:
        raise ValueError('Backup readback checksum mismatch')
    restore_isolated(downloaded,settings.cloud_backup_encryption_key)
    return {**verified,'drive_readback_verified':True,'sha256':digest,
        'bytes':len(payload),'verified_at':datetime.now(timezone.utc).isoformat()}


def run_scheduled_backup(session,settings):
    if not settings.cloud_backup_enabled: return
    from ..connectors.google import upload_encrypted_backup,download_encrypted_backup_file,prune_verified_backup_tier
    from ..models import ConnectionStatus
    from ..vault_models import CloudBackupRun
    consent=session.get(ConnectionStatus,'google_drive')
    if consent and consent.status=='requires_authorization': return
    today=datetime.now(timezone.utc).date()
    row=session.scalar(select(CloudBackupRun).where(CloudBackupRun.backup_date==today.isoformat()).with_for_update())
    if row is not None and row.status!='retry_requested':return
    if row is None:
        row=CloudBackupRun(backup_date=today.isoformat(),status='running');session.add(row)
    else:row.status='running';row.failure_category=None
    session.flush()
    import tempfile
    from pathlib import Path
    from .stream_backup import write_snapshot,restore_verify,digest_file
    # Only ciphertext reaches temporary storage. Plaintext is bounded per row.
    with tempfile.TemporaryDirectory(prefix='ahsan-encrypted-backup-') as folder:
        path=Path(folder)/'snapshot.aosvaultbak'
        info=write_snapshot(session.get_bind(),path,settings.cloud_backup_encryption_key)
        # Do not double production database storage/WAL for a restore test. The
        # row-stream verifier uses bounded RAM SQLite; PostgreSQL compatibility
        # is tested separately in the isolated synthetic database.
        destination=None
        verified=restore_verify(path,settings.cloud_backup_encryption_key,destination)
        digest=info['sha256']
        tiers=['daily']+(['weekly'] if today.weekday()==6 else [])+(['monthly'] if today.day==1 else [])
        for tier in tiers:
            uploaded=upload_encrypted_backup(session,settings,filename=f'ahsanos-cloud-{today}-{tier}.aosvaultbak',tier=tier,sha256_hex=digest,encrypted_path=str(path),include_file_id=True,defer_retention=True)
            downloaded=Path(folder)/(tier+'-readback.aosvaultbak')
            download_encrypted_backup_file(session,settings,uploaded['file_id'],downloaded)
            if digest_file(downloaded)!=digest:raise ValueError('Drive backup readback checksum mismatch')
            restore_verify(downloaded,settings.cloud_backup_encryption_key,destination)
            prune_verified_backup_tier(session,settings,tier)
    row.status='verified_uploaded';row.checksum=digest;row.verified_tables=verified['verified_tables']
    from .connections import record_connection
    record_connection(session,'google_drive',status='connected',success=True,details={'backup_verified':True,'backup_format':2})
    return verified


_background_thread=None
def schedule_background_backup(settings):
    """Keep bounded backup I/O outside the conversational worker's event loop."""
    global _background_thread
    if not settings.cloud_backup_enabled or (_background_thread and _background_thread.is_alive()):return
    import threading
    def run():
        from ..database import SessionLocal
        from ..vault_models import CloudBackupRun
        from .connections import record_connection
        from .event_store import queue_projection
        day=datetime.now(timezone.utc).date().isoformat()
        with SessionLocal() as session:
            try:run_scheduled_backup(session,settings);session.commit()
            except Exception as exc:
                session.rollback()
                row=session.scalar(select(CloudBackupRun).where(CloudBackupRun.backup_date==day))
                if row is not None and row.status=='verified_uploaded':return
                if row is None:row=CloudBackupRun(backup_date=day,status='failed');session.add(row)
                row.status='failed';row.failure_category=type(exc).__name__
                record_connection(session,'google_drive',status='error',failure_category='backup_failed',manual_intervention_required=True)
                queue_projection(session,event_id=None,user_id=settings.user_id,target='telegram',job_type='backup_alert',
                    payload={'chat_id':settings.telegram_allowed_user_id,'text':'Cloud backup verification failed. Existing backups remain intact; logging and reminders continue. Check Connections.'},dedupe_key='cloud-backup-alert:'+day)
                session.commit()
    _background_thread=threading.Thread(target=run,name='ahsan-encrypted-backup',daemon=True)
    _background_thread.start()
