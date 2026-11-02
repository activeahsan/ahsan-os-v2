"""Read-only cloud snapshot with encrypted output and an isolated restore verification.

Railway credentials and plaintext rows stay in process memory. Never prints variables.
"""
import base64
from datetime import datetime, date, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import shutil
import uuid
import zlib
import os
import argparse
from sqlalchemy import MetaData, create_engine, select
from ahsan_os.crypto import encrypt_secret, decrypt_secret, read_key

ROOT=Path(__file__).resolve().parents[1]
PROJECT='b1490178-c544-4955-870f-dc25288bf7ca'
ENVIRONMENT='365c88c6-5a8a-4ca0-a4ed-0790136595dd'
MAGIC=b'AHSAN-CLOUD-SNAPSHOT-1\0'

def encode(value):
    if isinstance(value,(datetime,date)):return {'$type':type(value).__name__,'value':value.isoformat()}
    if isinstance(value,Decimal):return {'$type':'decimal','value':str(value)}
    if isinstance(value,(bytes,memoryview)):return {'$type':'bytes','value':base64.b64encode(bytes(value)).decode()}
    return value

def decode(value):
    if not isinstance(value,dict) or set(value)!={'$type','value'}:return value
    kind=value['$type'];raw=value['value']
    if kind=='datetime':return datetime.fromisoformat(raw)
    if kind=='date':return date.fromisoformat(raw)
    if kind=='decimal':return Decimal(raw)
    if kind=='bytes':return base64.b64decode(raw)
    raise ValueError('Unsupported snapshot type')

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verify-source',action='store_true')
    args=parser.parse_args()
    # Temporary SSH access was explicitly approved by the owner. No public DB proxy.
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    from ahsan_os.database import Base
    from ahsan_os import models
    from sqlalchemy import Table,Column,String
    railway=[os.environ['AHSAN_RAILWAY_BIN']] if os.environ.get('AHSAN_RAILWAY_BIN') else ['npx.cmd','--yes','@railway/cli']
    directory=Path(tempfile.mkdtemp(prefix='ahsan-backup-ssh-')).resolve()
    ssh_directory=Path.home()/'.ssh'
    ssh_directory.mkdir(exist_ok=True)
    identity=ssh_directory/('id_ed25519_ahsan_backup_'+uuid.uuid4().hex)
    private=Ed25519PrivateKey.generate()
    identity.write_bytes(private.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.OpenSSH,serialization.NoEncryption()))
    identity.with_suffix('.pub').write_bytes(private.public_key().public_bytes(serialization.Encoding.OpenSSH,serialization.PublicFormat.OpenSSH))
    if __import__('os').name=='nt':
        subprocess.run(['icacls',str(directory),'/inheritance:r','/grant:r',__import__('getpass').getuser()+':(OI)(CI)F'],capture_output=True,check=True)
        subprocess.run(['icacls',str(identity),'/inheritance:r','/grant:r',__import__('getpass').getuser()+':F'],capture_output=True,check=True)
    fingerprint=subprocess.run(['ssh-keygen','-lf',str(identity.with_suffix('.pub'))],capture_output=True,text=True,check=True).stdout.split()[1]
    registered=False
    remote="""
import base64,json,os,zlib,hashlib
from pathlib import Path
from datetime import date,datetime
from decimal import Decimal
from sqlalchemy import create_engine,MetaData,select
from ahsan_os.crypto import encrypt_secret
def enc(v):
 if isinstance(v,(date,datetime)):return {'$type':type(v).__name__,'value':v.isoformat()}
 if isinstance(v,Decimal):return {'$type':'decimal','value':str(v)}
 if isinstance(v,(bytes,memoryview)):return {'$type':'bytes','value':base64.b64encode(bytes(v)).decode()}
 return v
url=os.environ['DATABASE_URL'].replace('postgresql://','postgresql+psycopg://',1)
engine=create_engine(url,hide_parameters=True,isolation_level='REPEATABLE READ')
metadata=MetaData();snapshot={}
with engine.connect() as conn,conn.begin():
 metadata.reflect(conn)
 for table in metadata.sorted_tables:
  snapshot[table.name]=[{k:enc(v) for k,v in r.items()} for r in conn.execute(select(table)).mappings()]
payload=json.dumps(snapshot,ensure_ascii=False,sort_keys=True).encode()
print('AHSAN_SNAPSHOT:'+base64.b64encode(encrypt_secret(zlib.compress(payload,9),os.environ['GOOGLE_TOKEN_ENCRYPTION_KEY'])).decode())
root=Path('/app')
files=sorted(p for folder in ('ahsan_os','alembic') for p in (root/folder).rglob('*.py') if '__pycache__' not in p.parts)
print('AHSAN_SOURCE:'+json.dumps({p.relative_to(root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in files},sort_keys=True))
"""
    try:
        print(json.dumps({'stage':'temporary_backup_access'}),flush=True)
        # Registration can succeed even when the client times out. Always
        # inspect/remove this exact public fingerprint in the finally block.
        registered=True
        subprocess.run(railway+['ssh','keys','add','--key',str(identity.with_suffix('.pub')),'--name','Ahsan temporary verified backup'],cwd=ROOT,input='y\n',capture_output=True,text=True,check=True,timeout=45)
        print(json.dumps({'stage':'encrypted_cloud_snapshot'}),flush=True)
        code=base64.b64encode(remote.encode()).decode()
        command="python -c 'import base64;exec(base64.b64decode(\""+code+"\"))'"
        result=subprocess.run(railway+['ssh','--project',PROJECT,'--environment',ENVIRONMENT,'--service','api','--identity-file',str(identity),command],cwd=ROOT,capture_output=True,text=True,check=True,timeout=120)
        encoded=next(line.split(':',1)[1] for line in result.stdout.splitlines() if line.startswith('AHSAN_SNAPSHOT:'))
        variables=json.loads(subprocess.run(railway+['variables','--project',PROJECT,'--environment',ENVIRONMENT,'--service','api','--json'],cwd=ROOT,capture_output=True,text=True,check=True).stdout)
        snapshot=json.loads(zlib.decompress(decrypt_secret(base64.b64decode(encoded),variables['GOOGLE_TOKEN_ENCRYPTION_KEY'])))
        if args.verify_source:
            actual=json.loads(next(line.split(':',1)[1] for line in result.stdout.splitlines() if line.startswith('AHSAN_SOURCE:')))
            from tools.conversation_quality_release import source_hashes
            expected=source_hashes(ROOT)
            if actual!=expected:raise ValueError('Deployed application source does not match local release')
            print(json.dumps({'deployed_source_matches':True,'application_migration_files':len(actual),
                'manifest_sha256':hashlib.sha256(json.dumps(actual,sort_keys=True).encode()).hexdigest()}),flush=True)
    finally:
        if registered:
            keys=subprocess.run(railway+['ssh','keys','list'],cwd=ROOT,capture_output=True,text=True,check=True,timeout=45)
            if fingerprint in keys.stdout:
                removal=subprocess.run(railway+['ssh','keys','remove',fingerprint],cwd=ROOT,input='y\n',capture_output=True,text=True,timeout=45)
                if removal.returncode!=0:raise RuntimeError('Temporary Railway SSH access requires manual removal: '+fingerprint)
            print(json.dumps({'temporary_backup_access_removed':True}),flush=True)
        # Explicitly checked task-owned temporary directory; never recurse into a parent.
        if directory.name.startswith('ahsan-backup-ssh-') and directory.parent==Path(tempfile.gettempdir()).resolve():
            shutil.rmtree(directory)
        identity.unlink(missing_ok=True)
        identity.with_suffix('.pub').unlink(missing_ok=True)
    metadata=Base.metadata
    if 'alembic_version' in snapshot and 'alembic_version' not in metadata.tables:
        Table('alembic_version',metadata,Column('version_num',String(32),primary_key=True))
    if set(snapshot)-set(metadata.tables):raise RuntimeError('Unknown cloud schema table; snapshot must not be deployed over')
    payload=json.dumps({'format':1,'created_at':datetime.now(timezone.utc).isoformat(),'tables':snapshot},ensure_ascii=False,sort_keys=True).encode()
    key=read_key(ROOT/'data'/'keys'/'backup_encryption.key')
    encrypted=encrypt_secret(zlib.compress(payload,9),key)
    restored=json.loads(zlib.decompress(decrypt_secret(encrypted,key)))
    if hashlib.sha256(json.dumps(restored['tables'],sort_keys=True).encode()).digest()!=hashlib.sha256(json.dumps(snapshot,sort_keys=True).encode()).digest():
        raise RuntimeError('Encrypted restore checksum mismatch')
    # Full data insertion into a disposable in-memory DB verifies the relational snapshot shape.
    trial=create_engine('sqlite+pysqlite:///:memory:',hide_parameters=True)
    metadata.create_all(trial)
    counts={}
    with trial.begin() as connection:
        for table in metadata.sorted_tables:
            rows=[{key:decode(value) for key,value in row.items()} for row in restored['tables'].get(table.name,[])]
            if rows:connection.execute(table.insert(),rows)
            counts[table.name]=len(list(connection.execute(select(table)).mappings()))
            if counts[table.name]!=len(rows):raise RuntimeError('Restore row count mismatch')
    trial.dispose()
    target=ROOT.parent/'Backups'/'cloud-snapshots'/('pre-dashboard-repair-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'.aosdb')
    target.parent.mkdir(parents=True,exist_ok=True)
    with target.open('xb') as handle:handle.write(MAGIC+encrypted)
    print(json.dumps({'encrypted':True,'restore_verified':True,'tables':len(snapshot),'restored_schema_tables':len(counts),'rows':sum(counts.values()),'path':str(target)}))

if __name__=='__main__':
    try:main()
    except Exception as error:
        diagnostic = None
        if isinstance(error, subprocess.CalledProcessError):
            diagnostic = {'stage':'ssh_key' if 'keys' in error.cmd else 'ssh_transport',
                          'exit':error.returncode,'stderr':str(error.stderr or '')[:300]}
        print(json.dumps({'backup_failed':True,'category':type(error).__name__,'diagnostic':diagnostic}))
        raise SystemExit(1)
