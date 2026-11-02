"""Version-2 encrypted row stream. Disk contains ciphertext only, never plaintext.

Each frame is independently SecretBox authenticated; the encrypted final digest
binds order, table names, counts and completeness. Legacy format remains readable.
"""
import hashlib,json,struct,zlib,uuid
from pathlib import Path
from sqlalchemy import MetaData,Table,Column,String,select,create_engine
from ..crypto import encrypt_secret,decrypt_secret
from ..database import Base

MAGIC=b'AHSAN-CLOUD-VAULT-BACKUP-2\0'
MAX_FRAME=24*1024*1024
MAX_PLAIN=32*1024*1024
MAX_ARCHIVE=1024*1024*1024

def digest_file(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for part in iter(lambda:f.read(1024*1024),b''):h.update(part)
    return h.hexdigest()

def write_snapshot(engine,path,key,*,batch_rows=1):
    from .cloud_backup import encode
    if type(batch_rows) is not int or not 1 <= batch_rows <= 32:
        raise ValueError('Backup fetch batch must be between 1 and 32 rows')
    h=hashlib.sha256();counts={};size=len(MAGIC)
    with open(path,'xb') as out,engine.connect() as conn:
        if engine.dialect.name=='postgresql':conn=conn.execution_options(isolation_level='REPEATABLE READ')
        with conn.begin():
            if engine.dialect.name=='postgresql':
                conn.exec_driver_sql('SET TRANSACTION READ ONLY')
                conn.exec_driver_sql("SET LOCAL statement_timeout='120s'")
                conn.exec_driver_sql("SET LOCAL lock_timeout='5s'")
            metadata=MetaData();metadata.reflect(conn)
            out.write(MAGIC)
            def emit(value,final=False):
                nonlocal size
                raw=json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()
                if len(raw)>MAX_PLAIN:raise ValueError('Backup row exceeds bounded decoder')
                if not final:h.update(raw)
                cipher=encrypt_secret(zlib.compress(raw,6),key)
                if len(cipher)>MAX_FRAME:raise ValueError('Backup frame exceeds bound')
                size+=4+len(cipher)
                if size>MAX_ARCHIVE:raise ValueError('Backup archive exceeds bound')
                out.write(struct.pack('>I',len(cipher)));out.write(cipher)
            for table in metadata.sorted_tables:
                counts[table.name]=0;emit({'kind':'table','name':table.name})
                query=select(table).order_by(*table.primary_key.columns)
                rows=conn.execution_options(stream_results=True,yield_per=batch_rows).execute(query).mappings()
                for row in rows:
                    emit({'kind':'row','value':{k:encode(v) for k,v in row.items()}})
                    counts[table.name]+=1
                rows.close()
            emit({'kind':'end','counts':counts,'digest':h.hexdigest()},True)
    return {'sha256':digest_file(path),'bytes':size,'tables':len(counts),'rows':sum(counts.values())}

def frames(path,key):
    h=hashlib.sha256();counts={};table=None;total=len(MAGIC)
    with open(path,'rb') as f:
        if f.read(len(MAGIC))!=MAGIC:raise ValueError('Unsupported stream backup')
        while True:
            length=f.read(4)
            if len(length)!=4:raise ValueError('Missing authenticated backup footer')
            size=struct.unpack('>I',length)[0];total+=4+size
            if not 40<=size<=MAX_FRAME or total>MAX_ARCHIVE:raise ValueError('Invalid backup frame size')
            cipher=f.read(size)
            if len(cipher)!=size:raise ValueError('Truncated backup frame')
            dec=zlib.decompressobj();raw=dec.decompress(decrypt_secret(cipher,key),MAX_PLAIN+1)
            if len(raw)>MAX_PLAIN or not dec.eof or dec.unused_data:raise ValueError('Invalid compressed frame')
            value=json.loads(raw)
            if value.get('kind')=='end':
                if value.get('digest')!=h.hexdigest() or value.get('counts')!=counts or f.read(1):raise ValueError('Backup integrity mismatch')
                yield value;return
            h.update(raw)
            if value.get('kind')=='table':
                table=value['name']
                if table in counts:raise ValueError('Repeated backup table')
                counts[table]=0
            elif value.get('kind')=='row' and table:counts[table]+=1
            else:raise ValueError('Invalid backup sequence')
            yield value

def restore_verify(path,key,engine=None):
    """Brand-new isolated schema, always rolled back; bounded per-row readback."""
    from .cloud_backup import encode,decode
    own=engine is None
    engine=engine or create_engine('sqlite+pysqlite:///:memory:',hide_parameters=True)
    postgres=engine.dialect.name=='postgresql'
    if not postgres and not own and str(engine.url)!='sqlite+pysqlite:///:memory:':raise ValueError('Isolated destination required')
    schema='ahsan_restore_'+uuid.uuid4().hex if postgres else None
    metadata=MetaData()
    # Match existing constraints while permitting self-references in PK order.
    for t in Base.metadata.sorted_tables:
        copy=t.to_metadata(metadata,schema=schema)
        if postgres:
            for fk in copy.foreign_key_constraints:fk.deferrable=True;fk.initially='DEFERRED'
    Table('alembic_version',metadata,Column('version_num',String(32),primary_key=True),schema=schema)
    tables={t.name:t for t in metadata.tables.values()};count=0;current=None;footer=None
    try:
        with engine.connect() as conn:
            transaction=conn.begin()
            try:
                if postgres:
                    conn.exec_driver_sql("SET LOCAL statement_timeout='120s'")
                    conn.exec_driver_sql("SET LOCAL lock_timeout='5s'")
                    conn.exec_driver_sql('CREATE SCHEMA "'+schema+'"')
                else:
                    # No plaintext files and no unbounded growth: at most
                    # 384 MiB of SQLite pages, plus bounded per-row buffers.
                    conn.exec_driver_sql('PRAGMA page_size=4096')
                    conn.exec_driver_sql('PRAGMA max_page_count=98304')
                    conn.exec_driver_sql('PRAGMA temp_store=MEMORY')
                metadata.create_all(conn)
                for frame in frames(path,key):
                    if frame['kind']=='table':
                        current=tables.get(frame['name'])
                        if current is None:raise ValueError('Unknown backup table')
                    elif frame['kind']=='row':
                        values={k:decode(v) for k,v in frame['value'].items()}
                        if set(values)!={c.name for c in current.columns}:raise ValueError('Backup schema drift')
                        conn.execute(current.insert(),values)
                        query=select(current).where(*(c==values[c.name] for c in current.primary_key))
                        restored=conn.execute(query).mappings().one()
                        if {k:encode(v) for k,v in restored.items()}!=frame['value']:raise ValueError('Backup readback mismatch')
                        count+=1
                    else:footer=frame
                if postgres:conn.exec_driver_sql('SET CONSTRAINTS ALL IMMEDIATE')
                elif conn.exec_driver_sql('PRAGMA foreign_key_check').first():raise ValueError('Backup reference mismatch')
                if not footer:raise ValueError('Backup footer missing')
                return {'verified_tables':len(footer['counts']),'verified_rows':count,'restore_backend':'postgresql_transactional_stream' if postgres else 'sqlite_stream'}
            finally:transaction.rollback()
    finally:
        if own:engine.dispose()
