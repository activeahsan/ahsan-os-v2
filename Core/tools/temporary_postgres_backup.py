"""Owner-approved temporary endpoint, verified TLS, read-only backup, cleanup.

No credentials, public endpoints, rows, private text or provider payloads printed.
No trust-on-first-use certificate pinning or transport fallback is permitted.
"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import socket
import ssl
import struct
import tempfile
import time

from sqlalchemy import create_engine, MetaData, select
from sqlalchemy.engine import make_url
from ahsan_os.crypto import read_key
from ahsan_os.services.cloud_backup import encode, decode, pack, unpack, restore_isolated
from tools.backup_cloud_snapshot import ROOT, PROJECT, ENVIRONMENT
from tools.rollout_conversation_v4 import cli, variables
from tools.backlog_production_release import approved_source

DATABASE_SERVICE='553c1f7c-f325-47e3-9793-c93d0cb3e1b2'
FLAGS=('--project',PROJECT,'--environment',ENVIRONMENT,'--service',DATABASE_SERVICE,'--json')
REPORT=ROOT/'data/monitoring/temporary-postgres-backup-20261019.json'


def proxies():
    value=json.loads(cli('tcp-proxy','list',*FLAGS))
    rows=value.get('proxies') if isinstance(value,dict) else value
    if not isinstance(rows,list):raise ValueError('Unexpected proxy inventory')
    return rows


@contextmanager
def temporary_proxy(evidence):
    before=proxies()
    if before:raise ValueError('Existing endpoint must not be changed or removed')
    attempted=False
    identity=None
    try:
        attempted=True
        raw=json.loads(cli('tcp-proxy','create','--port','5432',*FLAGS))
        value=raw.get('proxy',raw.get('tcpProxy',raw)) if isinstance(raw,dict) else None
        if not isinstance(value,dict) or not value.get('id'):
            raise ValueError('Proxy creation response unavailable; inspect cleanup inventory')
        identity=value['id']
        evidence.update(proxy_id=identity,created_at=datetime.now(timezone.utc).isoformat())
        yield value
    finally:
        if attempted:
            # Creation can succeed before the CLI times out. Baseline was empty;
            # the provider allows only one proxy per selected service instance.
            current=proxies()
            added=[v for v in current if v.get('id') not in {p.get('id') for p in before}]
            if identity and any(v.get('id')!=identity for v in added):
                raise RuntimeError('Unexpected concurrent networking change; manual cleanup required')
            if len(added)>1:raise RuntimeError('Unexpected endpoint inventory; manual cleanup required')
            for value in added:
                cli('tcp-proxy','delete',value['id'],'--yes',*FLAGS)
            after=proxies()  # independent provider request, not delete acknowledgement
            evidence.update(endpoint_removed=not after,removal_independently_verified=not after,
                removed_at=datetime.now(timezone.utc).isoformat())
            if after:raise RuntimeError('Temporary endpoint removal not verified')


def authenticated_trust(path):
    """Public trust chain retrieved through authenticated selected-volume access."""
    from cryptography import x509
    report=json.loads(Path(path).read_text(encoding='utf-8'))
    if report.get('source')!='authenticated Railway selected PostgreSQL volume' or not report.get('temporary_key_removed_verified'):
        raise ValueError('Authenticated certificate provenance required')
    certificates={}
    for name in ('root.crt','server.crt'):
        entry=report[name];raw=Path(entry['path']).read_bytes()
        if hashlib.sha256(raw).hexdigest()!=entry['sha256'] or b'PRIVATE KEY' in raw:
            raise ValueError('Public certificate evidence changed')
        certificates[name]=(raw,x509.load_pem_x509_certificate(raw))
    root=certificates['root.crt'][1];server=certificates['server.crt'][1]
    if not root.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
        raise ValueError('Database root is not a CA')
    server.verify_directly_issued_by(root);root.verify_directly_issued_by(root)
    now=datetime.now(timezone.utc)
    if any(not (cert.not_valid_before_utc<=now<cert.not_valid_after_utc) for _,cert in certificates.values()):
        raise ValueError('Database certificate outside validity period')
    hostname='postgres.railway.internal'
    if hostname not in server.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName):
        raise ValueError('Expected database service identity absent')
    from cryptography.hazmat.primitives.serialization import Encoding
    # Trust the exact public service certificate obtained via provider auth as
    # well as its CA. Python's existing strict/partial-chain settings stay intact;
    # no verification flag is cleared to accept the CA's missing keyUsage field.
    return (certificates['root.crt'][0]+certificates['server.crt'][0]).decode('ascii'),hostname,hashlib.sha256(server.public_bytes(Encoding.DER)).hexdigest()


def verified_tls(host,port,evidence,trust=None):
    context=ssl.create_default_context()
    hostname=host
    if trust:
        roots,hostname,pinned=trust
        context.load_verify_locations(cadata=roots)
    if context.verify_mode!=ssl.CERT_REQUIRED or not context.check_hostname:
        raise RuntimeError('Certificate and hostname verification required')
    with socket.create_connection((host,port),timeout=10) as raw:
        raw.settimeout(10)
        raw.sendall(struct.pack('!II',8,80877103))
        if raw.recv(1)!=b'S':raise ValueError('Server did not offer PostgreSQL TLS')
        with context.wrap_socket(raw,server_hostname=hostname) as secured:
            actual=hashlib.sha256(secured.getpeercert(binary_form=True)).hexdigest()
            if trust and actual!=pinned:raise ValueError('Selected database certificate mismatch')
            evidence.update(tls_verified=True,hostname_verified=True,tls_version=secured.version(),
                certificate_sha256=actual,authenticated_provider_trust=bool(trust),
                verified_service_identity=hostname)
    if trust:return roots
    # Export only OS-trusted PUBLIC roots for libpq's independent verify-full.
    roots=context.get_ca_certs(binary_form=True)
    if not roots:raise RuntimeError('Trusted system roots unavailable')
    return ''.join(ssl.DER_cert_to_PEM_cert(value) for value in roots)


def capture(proxy,evidence,trust=None):
    host=proxy.get('domain');port=proxy.get('proxyPort')
    if not isinstance(host,str) or not isinstance(port,int):raise ValueError('Endpoint metadata incomplete')
    roots=verified_tls(host,port,evidence,trust) if trust else verified_tls(host,port,evidence)
    config=variables('Postgres')
    database_url=make_url(config['DATABASE_URL'])
    identity=trust[1] if trust else host
    if trust and database_url.host!=identity:raise ValueError('Authenticated database configuration identity mismatch')
    url=database_url.set(drivername='postgresql+psycopg',host=identity,port=port,query={})
    address={'hostaddr':socket.gethostbyname(host)} if trust else {}
    start=time.monotonic()
    with tempfile.TemporaryDirectory(prefix='ahsan-public-trust-roots-') as folder:
        ca=Path(folder)/'roots.pem';ca.write_text(roots,encoding='ascii')
        engine=create_engine(url,hide_parameters=True,isolation_level='REPEATABLE READ',pool_pre_ping=False,
            connect_args={**address,'sslmode':'verify-full','sslrootcert':str(ca),'connect_timeout':10,
                'options':'-c default_transaction_read_only=on -c statement_timeout=15000 -c lock_timeout=5000 -c idle_in_transaction_session_timeout=20000'})
        try:
            with engine.connect() as connection, connection.begin():
                if connection.exec_driver_sql('SHOW transaction_read_only').scalar()!='on':
                    raise RuntimeError('Read-only transaction was not enforced')
                if connection.exec_driver_sql('SHOW transaction_isolation').scalar()!='repeatable read':
                    raise RuntimeError('Repeatable-read transaction was not enforced')
                secure=connection.exec_driver_sql('SELECT ssl,version FROM pg_stat_ssl WHERE pid=pg_backend_pid()').one()
                if not secure.ssl:raise RuntimeError('Database connection was not TLS')
                evidence.update(database_readonly=True,isolation='repeatable read',libpq_sslmode='verify-full')
                metadata=MetaData();metadata.reflect(connection)
                tables={}
                for table in metadata.sorted_tables:
                    if time.monotonic()-start>180:raise TimeoutError('Snapshot time bound exceeded')
                    tables[table.name]=[{k:encode(v) for k,v in row.items()} for row in
                        connection.execute(select(table).order_by(*table.primary_key.columns)).mappings()]
                return {'format':1,'tables':tables}
        finally:engine.dispose()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--production-backup-approved',action='store_true',required=True)
    parser.add_argument('--provider-certificate-evidence',type=Path)
    args=parser.parse_args()
    approved_source()
    trust=authenticated_trust(args.provider_certificate_evidence) if args.provider_certificate_evidence else None
    evidence={'purpose':'encrypted recovery backup only','credentials_changed':False,
        'tls_verified':False,'endpoint_removed':False,'production_deployed':False}
    try:
        with temporary_proxy(evidence) as proxy:
            data=capture(proxy,evidence,trust)
        # Endpoint is gone before local encryption/readback/restore work begins.
        key=read_key(ROOT/'data/keys/backup_encryption.key')
        payload=pack(data,key)
        if unpack(payload,key)!=data:raise RuntimeError('Encrypted readback mismatch')
        target=ROOT.parent/'Backups/cloud-snapshots'/('pre-backlog-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'.aosvaultbak')
        with target.open('xb') as output:output.write(payload)
        restored=restore_isolated(payload,key)
        heads=[decode(row['version_num']) for row in data['tables'].get('alembic_version',[])]
        evidence.update(encrypted_backup=str(target),backup_sha256=hashlib.sha256(payload).hexdigest(),
            isolated_restore=restored,migration_heads=heads,migration_parity=heads==['0013_time_policy'])
        if heads!=['0013_time_policy']:raise RuntimeError('Production migration drift; release blocked')
    except BaseException as exc:
        evidence.update(failed=True,failure_category=type(exc).__name__)
        if isinstance(exc,ssl.SSLCertVerificationError):
            evidence.update(certificate_verification_code=exc.verify_code,
                certificate_verification_reason=exc.verify_message,tls_downgraded=False)
        raise
    finally:
        REPORT.write_text(json.dumps(evidence,indent=2),encoding='utf-8')
        print(json.dumps(evidence))


if __name__=='__main__':
    try:main()
    except BaseException as exc:
        if isinstance(exc,SystemExit) and exc.code==0:raise
        print(json.dumps({'backup_not_completed':True,'category':type(exc).__name__}))
        raise SystemExit(1) from None
