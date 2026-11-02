"""Bounded authenticated recovery access; never prints private remote output."""
import argparse
import getpass
import json
import os
from pathlib import Path
import subprocess
import uuid
import tempfile
import base64
import hashlib
from datetime import datetime, timezone
from contextlib import contextmanager
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization
from tools.rollout_conversation_v4 import cli
from tools.backup_cloud_snapshot import ROOT, PROJECT, ENVIRONMENT


@contextmanager
def access():
    identity = Path.home()/'.ssh'/('id_ed25519_ahsan_restore_'+uuid.uuid4().hex)
    private = Ed25519PrivateKey.generate()
    identity.write_bytes(private.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()))
    public = identity.with_suffix('.pub')
    public.write_bytes(private.public_key().public_bytes(serialization.Encoding.OpenSSH,
        serialization.PublicFormat.OpenSSH))
    subprocess.run(['icacls', str(identity), '/inheritance:r', '/grant:r',
        getpass.getuser()+':F'], capture_output=True, check=True)
    fingerprint = subprocess.run(['ssh-keygen','-lf',str(public)],capture_output=True,
        text=True,check=True).stdout.split()[1]
    try:
        cli('ssh','keys','add','--key',str(public),'--name','Ahsan bounded service restoration',input='y\n')
        yield identity
    finally:
        if fingerprint in cli('ssh','keys','list'):
            cli('ssh','keys','remove',fingerprint,input='y\n')
        removed = fingerprint not in cli('ssh','keys','list')
        identity.unlink(missing_ok=True)
        public.unlink(missing_ok=True)
        print(json.dumps({'temporary_access_removed_verified':removed}),flush=True)
        if not removed: raise RuntimeError('Temporary access cleanup requires attention')


def remote(identity, service, command, timeout=30):
    args=[os.environ['AHSAN_RAILWAY_BIN'],'ssh',
        '--project',PROJECT,'--environment',ENVIRONMENT,'--service',service,
        '--identity-file',str(identity),command]
    process=subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,cwd=ROOT)
    try:out,err=process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        subprocess.run(['taskkill','/PID',str(process.pid),'/T','/F'],capture_output=True,timeout=10)
        try:process.communicate(timeout=5)
        except subprocess.TimeoutExpired:pass
        raise
    return subprocess.CompletedProcess(args,process.returncode,out,err)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('operation',choices=['probe','backup','worker-observe','resume'])
    parser.add_argument('--capsule',type=Path)
    args=parser.parse_args()
    if args.operation=='resume':
        if not args.capsule:raise ValueError('Encrypted continuation capsule required')
        from ahsan_os.crypto import decrypt_secret,read_key
        from cryptography import x509
        from cryptography.hazmat.primitives.serialization import load_pem_private_key,pkcs7
        import gzip
        value=json.loads(decrypt_secret(args.capsule.read_bytes(),read_key(ROOT/'data/keys/backup_encryption.key')))
        wire=base64.b64decode(value['wire'])
        cipher=base64.b64decode(b''.join(wire.splitlines()),validate=True)
        cert=x509.load_pem_x509_certificate(value['certificate'].encode())
        private=load_pem_private_key(value['private_key'].encode(),None)
        raw=gzip.decompress(pkcs7.pkcs7_decrypt_der(cipher,cert,private,[]))
        finalize_snapshot(subprocess.CompletedProcess([],0,raw,b''))
        return
    with access() as identity:
        if args.operation=='backup':
            backup(identity)
            return
        if args.operation=='worker-observe':
            sql="""BEGIN READ ONLY; SELECT json_build_object(
              'build',details->>'build','execution_mode',details->>'execution_mode',
              'queue_processing_enabled',details->'queue_processing_enabled',
              'maintenance_enabled',details->'maintenance_enabled',
              'fresh',last_success_at>now()-interval '2 minutes',
              'migration_head',(SELECT version_num FROM alembic_version))
              FROM connection_status WHERE integration='cloud_worker'; COMMIT;"""
            encoded=base64.b64encode(sql.encode()).decode()
            script=('cert=$(find /var/lib/postgresql /certs -name root.crt -type f 2>/dev/null | head -n 1); '
                'export PGHOST=localhost PGSSLMODE=verify-full PGSSLROOTCERT="$cert" '
                'PGUSER="${PGUSER:-$POSTGRES_USER}" PGDATABASE="${PGDATABASE:-$POSTGRES_DB}" '
                'PGPASSWORD="${PGPASSWORD:-$POSTGRES_PASSWORD}" PGCONNECT_TIMEOUT=10; '
                'export PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=15000"; '
                'echo '+encoded+' | base64 -d | psql -XAtq -v ON_ERROR_STOP=1')
            payload=base64.b64encode(script.encode()).decode()
            result=remote(identity,'Postgres',"/bin/sh -c 'echo "+payload+" | base64 -d | /bin/sh'")
            if result.returncode:raise RuntimeError('Worker observation inspection failed')
            values=[]
            for line in result.stdout.splitlines():
                try:values.append(json.loads(line))
                except (ValueError,UnicodeDecodeError):pass
            if len(values)!=1:raise RuntimeError('Worker observation receipt unavailable')
            receipt=values[0]
            if (receipt.get('execution_mode')!='observe' or receipt.get('fresh') is not True or
                receipt.get('queue_processing_enabled') is not False or
                receipt.get('maintenance_enabled') is not False):
                raise RuntimeError('Worker is not freshly verified in observation mode')
            (ROOT/'data/monitoring/live-worker-observe-20261019.json').write_text(json.dumps(receipt,indent=2))
            print(json.dumps(receipt),flush=True)
            return
        for service in ('Postgres','api'):
            try:
                result=remote(identity,service,'/bin/sh -c \'printf AHSAN_REMOTE_READY; command -v pg_dump; command -v python; command -v psql\'')
                print(json.dumps({'service':service,'exit':result.returncode,
                    'authenticated_shell':b'AHSAN_REMOTE_READY' in result.stdout,
                    'pg_dump_available':b'/pg_dump' in result.stdout,
                    'python_available':b'/python' in result.stdout,
                    'psql_available':b'/psql' in result.stdout,
                    'lookup_failed':b'not found' in result.stderr,
                    'transport_failed':b'Connection' in result.stderr}),flush=True)
            except subprocess.TimeoutExpired:
                print(json.dumps({'service':service,'probe_timeout':True}),flush=True)


def backup(identity):
    # SQL is generated from server metadata, never interpolated personal input.
    # One psql connection holds a read-only repeatable-read transaction throughout.
    sql = r"""
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT json_build_object('backup_meta',json_build_object(
 'readonly',current_setting('transaction_read_only'),
 'isolation',current_setting('transaction_isolation'),
 'tls',(SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()),
 'server_version',current_setting('server_version')));
SELECT json_build_object('table_header',table_name) FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY table_name;
SELECT format('SELECT json_build_object(''table'', %L, ''row'', q.r) FROM (SELECT json_build_object(%s) AS r FROM %I.%I ORDER BY %s) q',
 c.table_name,
 string_agg(format('%L, %s',c.column_name,CASE
 WHEN c.data_type='bytea' THEN format('CASE WHEN %I IS NULL THEN json_build_array(''json'',NULL) ELSE json_build_array(''bytes'',encode(%I,''base64'')) END',c.column_name,c.column_name)
 WHEN c.data_type IN ('timestamp with time zone','timestamp without time zone') THEN format('CASE WHEN %I IS NULL THEN json_build_array(''json'',NULL) ELSE json_build_array(''datetime'',to_char(%I AT TIME ZONE ''UTC'',''YYYY-MM-DD"T"HH24:MI:SS.US'')||''+00:00'') END',c.column_name,c.column_name)
 WHEN c.data_type='date' THEN format('CASE WHEN %I IS NULL THEN json_build_array(''json'',NULL) ELSE json_build_array(''date'',%I::text) END',c.column_name,c.column_name)
 WHEN c.data_type='numeric' THEN format('CASE WHEN %I IS NULL THEN json_build_array(''json'',NULL) ELSE json_build_array(''decimal'',%I::text) END',c.column_name,c.column_name)
 ELSE format('json_build_array(''json'',%I)',c.column_name) END),',' ORDER BY c.ordinal_position),
 c.table_schema,c.table_name,
 COALESCE((SELECT string_agg(quote_ident(k.column_name),',' ORDER BY k.ordinal_position)
 FROM information_schema.table_constraints tc JOIN information_schema.key_column_usage k
 ON tc.constraint_name=k.constraint_name AND tc.table_schema=k.table_schema
 WHERE tc.constraint_type='PRIMARY KEY' AND tc.table_schema=c.table_schema AND tc.table_name=c.table_name),'1'))
 FROM information_schema.columns c JOIN information_schema.tables t
 ON t.table_schema=c.table_schema AND t.table_name=c.table_name
 WHERE c.table_schema='public' AND t.table_type='BASE TABLE'
 GROUP BY c.table_schema,c.table_name ORDER BY c.table_name
\gexec
COMMIT;
"""
    encoded=base64.b64encode(sql.encode()).decode()
    script = ('cert=$(find /var/lib/postgresql /certs -name root.crt -type f 2>/dev/null | head -n 1); '
        'test -n "$cert" || exit 44; '
        'export PGHOST=localhost PGSSLMODE=verify-full PGSSLROOTCERT="$cert" '
        'PGUSER="${PGUSER:-$POSTGRES_USER}" PGDATABASE="${PGDATABASE:-$POSTGRES_DB}" PGPASSWORD="${PGPASSWORD:-$POSTGRES_PASSWORD}" '
        'PGCONNECT_TIMEOUT=10; '
        'export PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=15000 '
        '-c lock_timeout=5000 -c idle_in_transaction_session_timeout=20000"; '
        "printf '%s' "+encoded+' | base64 -d | psql -XAtq -v ON_ERROR_STOP=1 -v VERBOSITY=sqlstate')
    # Avoid nested double quotes being consumed by native Windows SSH argv.
    from cryptography import x509
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.serialization import pkcs7
    from datetime import timedelta
    keypair=rsa.generate_private_key(public_exponent=65537,key_size=3072)
    name=x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,'Ahsan ephemeral backup recipient')])
    now=datetime.now(timezone.utc)
    cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(keypair.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now-timedelta(minutes=1)).not_valid_after(now+timedelta(hours=2))
        .sign(keypair,hashes.SHA256()))
    token=uuid.uuid4().hex
    remote_cert='/var/lib/postgresql/data/ahsan_backup_'+token+'.pem'
    remote_cipher='/var/lib/postgresql/data/ahsan_backup_'+token+'.cms'
    file_flags=('volume','-p',PROJECT,'-e',ENVIRONMENT,'-s','553c1f7c-f325-47e3-9793-c93d0cb3e1b2',
        'files','-v','5bf4f692-7540-4cc7-b064-be9c8a198081')
    with tempfile.TemporaryDirectory(prefix='ahsan-encrypted-backup-') as temporary:
        cert_path=Path(temporary)/'recipient.pem'
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        cipher_path=Path(temporary)/'snapshot.cms'
        attempted=False
        try:
            attempted=True
            # Only the ephemeral PUBLIC certificate leaves this process. Remote
            # query output is encrypted as a stream, not buffered in PostgreSQL
            # or carried as a massive terminal line. pipefail rejects either leg.
            public64=base64.b64encode(cert_path.read_bytes()).decode()
            script='set -o pipefail; umask 077; echo '+public64+' | base64 -d > '+remote_cert+'; '+script+' | gzip -6 | openssl cms -encrypt -binary -aes256 -outform DER -out '+remote_cipher+' '+remote_cert
            shell_payload=base64.b64encode(script.encode()).decode()
            result=remote(identity,'Postgres',"/bin/sh -c 'echo "+shell_payload+" | base64 -d | /bin/sh'",timeout=180)
            if result.returncode==0:
                print(json.dumps({'snapshot_query_completed':True,'encrypted_transfer_started':True}),flush=True)
                transfer=remote(identity,'Postgres','base64 '+remote_cipher,timeout=180)
                if transfer.returncode:raise RuntimeError('Encrypted transfer failed; provider output withheld')
                # Preserve an encrypted continuation capsule before parsing so
                # a local decoder error never requires another database query.
                from ahsan_os.crypto import encrypt_secret,read_key
                capsule={'wire':base64.b64encode(transfer.stdout).decode(),
                    'certificate':cert.public_bytes(serialization.Encoding.PEM).decode(),
                    'private_key':keypair.private_bytes(serialization.Encoding.PEM,
                        serialization.PrivateFormat.PKCS8,serialization.NoEncryption()).decode()}
                capsule_path=ROOT.parent/'Backups/cloud-snapshots'/('encrypted-transfer-'+token+'.bin')
                capsule_path.write_bytes(encrypt_secret(json.dumps(capsule).encode(),read_key(ROOT/'data/keys/backup_encryption.key')))
                print(json.dumps({'encrypted_continuation_capsule':str(capsule_path)}),flush=True)
                import re
                wire=re.sub(rb'\x1b\[[0-?]*[ -/]*[@-~]',b'',transfer.stdout)
                encoded_lines=[line.strip() for line in wire.splitlines() if line.strip()]
                valid=[line for line in encoded_lines if re.fullmatch(rb'[A-Za-z0-9+/]+={0,2}',line)]
                print(json.dumps({'transfer_lines':len(encoded_lines),'base64_lines':len(valid),
                    'non_payload_lines':len(encoded_lines)-len(valid)}),flush=True)
                cipher_path.write_bytes(base64.b64decode(b''.join(valid),validate=True))
                import gzip
                decrypted=gzip.decompress(pkcs7.pkcs7_decrypt_der(cipher_path.read_bytes(),cert,keypair,[]))
                if len(decrypted)>512*1024*1024:raise RuntimeError('Snapshot size bound exceeded')
                result=subprocess.CompletedProcess(result.args,0,decrypted,result.stderr)
        finally:
            if attempted:
                # Exact task-owned files only; no database files are touched.
                cleanup='rm -f '+remote_cert+' '+remote_cipher
                cleaned=remote(identity,'Postgres',cleanup)
                checked=remote(identity,'Postgres','/bin/sh -c \'test ! -e '+remote_cert+' && test ! -e '+remote_cipher+'\'')
                if cleaned.returncode or checked.returncode:
                    raise RuntimeError('Temporary backup files cleanup not verified')
                print(json.dumps({'temporary_backup_files_removed_verified':True}),flush=True)
    if result.returncode:
        signals={k:v in result.stderr.lower() for k,v in {
            'tls':b'certificate','authentication':b'authentication failed',
            'sql':b'error:', 'missing_environment':b'no password',
            'root_missing':b'root certificate file', 'chain_rejected':b'verify failed',
            'host_mismatch':b'does not match host name',
            'refused':b'connection refused', 'timeout':b'timeout expired',
            'resolve':b'could not translate host', 'missing_file':b'no such file',
            'does_not_exist':b'does not exist', 'password':b'password'}.items()}
        import re
        signals['sqlstate']=re.findall(rb'(?:ERROR|FATAL):\s+([0-9A-Z]{5})\b',result.stderr)
        signals['sqlstate']=[v.decode() for v in signals['sqlstate']]
        prefix=re.search(rb'psql:\s+error:\s+([A-Za-z -]{1,100})',result.stderr)
        clean=re.sub(r'\x1b\[[0-9;]*[A-Za-z]','',result.stderr.decode(errors='replace'))
        from tools.rollout_conversation_v4 import variables
        for value in variables('Postgres').values():
            if isinstance(value,str) and len(value)>3:clean=clean.replace(value,'[private]')
        clean=re.sub(r'[A-Za-z0-9+/=]{60,}','[encoded command omitted]',clean)
        clean=re.sub(r'(?:[A-Za-z]:)?[/\\][^\s\"\']+','[path]',clean)
        partial=[]
        for line in result.stdout.splitlines():
            try:partial.append(json.loads(line))
            except (ValueError,UnicodeDecodeError):pass
        print(json.dumps({'backup_remote_exit':result.returncode,'failure_signals':signals,
            'safe_error_prefix':prefix.group(1).decode() if prefix else None,
            'redacted_transport_error':clean[:600],
            'snapshot_started':any('backup_meta' in v for v in partial),
            'partial_rows':sum('row' in v for v in partial)}))
        raise RuntimeError('Authenticated snapshot failed; private output withheld')
    finalize_snapshot(result)


def finalize_snapshot(result):
    lines=[]
    for line in result.stdout.splitlines():
        try: lines.append(json.loads(line))
        except (ValueError,UnicodeDecodeError): continue
    meta=next((v['backup_meta'] for v in lines if 'backup_meta' in v),{})
    if meta.get('readonly')!='on' or meta.get('isolation')!='repeatable read' or meta.get('tls') is not True:
        raise RuntimeError('Snapshot connection guarantees not verified')
    from ahsan_os.services.cloud_backup import encode,decode,pack,unpack,restore_isolated,restore_postgres_isolated
    from ahsan_os import vault_models
    from ahsan_os.crypto import read_key
    tables={v['table_header']:[] for v in lines if 'table_header' in v}
    if not tables:raise RuntimeError('Snapshot tables missing')
    for value in lines:
        if 'row' in value:
            # PostgreSQL encode(bytea,'base64') inserts RFC 2045 line breaks;
            # normalize that representation before the strict byte decoder.
            tables[value['table']].append({k:encode(decode(
                ['bytes',''.join(tag[1].split())] if tag[0]=='bytes' else tag))
                for k,tag in value['row'].items()})
    heads=[decode(r['version_num']) for r in tables.get('alembic_version',[])]
    if heads!=['0013_time_policy']:raise RuntimeError('Production migration parity changed')
    data={'format':1,'tables':tables}
    key=read_key(ROOT/'data/keys/backup_encryption.key')
    payload=pack(data,key)
    if unpack(payload,key)!=data:raise RuntimeError('Encrypted readback mismatch')
    target=ROOT.parent/'Backups/cloud-snapshots'/('pre-live-recovery-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'.aosvaultbak')
    with target.open('xb') as output:output.write(payload)
    verified=restore_isolated(payload,key)
    from sqlalchemy import create_engine
    isolated=create_engine('postgresql+psycopg://postgres@127.0.0.1:55436/ahsan_repair_synthetic',hide_parameters=True)
    try:verified_pg=restore_postgres_isolated(payload,key,isolated)
    finally:isolated.dispose()
    report={'encrypted_backup':str(target),'sha256':hashlib.sha256(payload).hexdigest(),
        'verified_tls':'libpq verify-full; authenticated SSH; localhost SAN',
        'readonly':True,'isolation':'repeatable read','migration_heads':heads,
        'restore':verified,'postgres_restore':verified_pg,'created_at':datetime.now(timezone.utc).isoformat()}
    (ROOT/'data/monitoring/live-recovery-backup-20261019.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report),flush=True)


if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(json.dumps({'operation_failed':type(exc).__name__}));raise SystemExit(1) from None
