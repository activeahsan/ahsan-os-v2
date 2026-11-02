"""Restore an encrypted cloud stream in an isolated PostgreSQL schema, then roll back.

Creates a separate local PostgreSQL cluster, never starts Core or a worker, and
stops PostgreSQL in finally. The work directory must not exist. Keep it private:
PostgreSQL WAL may retain data even though the test schema is rolled back.
"""
import argparse
import getpass
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'Core'))


def run(args):
    # A detached Windows postgres process can inherit PIPE handles from pg_ctl,
    # keeping communicate() open after pg_ctl exits. No provider output is needed.
    result = subprocess.run([str(v) for v in args], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=90)
    if result.returncode:
        raise RuntimeError(Path(args[0]).name + ' failed; private diagnostics retained locally')
    return result


def verify(postgres_bin, source, key_file, work, key_bundle=None):
    from sqlalchemy import create_engine
    from sqlalchemy.engine import URL
    from ahsan_os import models
    from ahsan_os.services.stream_backup import restore_verify, digest_file
    from ahsan_os.crypto import read_key, decrypt_secret
    if os.name != 'nt':
        raise ValueError('This entry point supports Windows only')
    if work.exists():
        raise ValueError('Recovery test requires a new work directory')
    if not source.is_file() or not key_file.is_file():
        raise ValueError('Source archive and recovery key must exist')
    for name in ('initdb.exe', 'pg_ctl.exe'):
        if not (postgres_bin / name).is_file():
            raise ValueError('PostgreSQL binaries unavailable')
    cloud_key = read_key(key_file)
    if key_bundle:
        cloud_key = json.loads(decrypt_secret(key_bundle.read_bytes(), cloud_key))['CLOUD_BACKUP_ENCRYPTION_KEY']
    work.mkdir(parents=True)
    run(['icacls', work, '/inheritance:r', '/grant:r', getpass.getuser() + ':(OI)(CI)F', 'SYSTEM:(OI)(CI)F'])
    password = secrets.token_urlsafe(48)
    pwfile = work / 'initdb-password.tmp'
    pwfile.write_text(password, encoding='ascii')
    started = False
    pgctl = postgres_bin / 'pg_ctl.exe'
    data = work / 'postgres-data'
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    try:
        try:
            run([postgres_bin / 'initdb.exe', '-D', data, '-U', 'ahsan_recovery',
                 '--auth=scram-sha-256', '--encoding=UTF8', '--locale=C', '--pwfile', pwfile])
        finally:
            pwfile.unlink(missing_ok=True)
        started = True
        run([pgctl, '-D', data, '-l', work / 'postgres.log', '-o',
             f'-h 127.0.0.1 -p {port} -c log_min_error_statement=panic -c log_statement=none -c log_error_verbosity=terse', '-w', 'start'])
        print(json.dumps({'stage': 'isolated_postgres_ready'}), flush=True)
        engine = create_engine(URL.create('postgresql+psycopg', username='ahsan_recovery',
            password=password, host='127.0.0.1', port=port, database='postgres'), hide_parameters=True)
        try:
            result = restore_verify(source, cloud_key, engine)
            from sqlalchemy import inspect
            if any(s.startswith('ahsan_restore_') for s in inspect(engine).get_schema_names()):
                raise RuntimeError('Isolated schema rollback not verified')
            result.update({'source_sha256': digest_file(source), 'schema_rollback_verified': True,
                           'production_services_started': False})
        finally:
            engine.dispose()
    finally:
        if started:
            run([pgctl, '-D', data, '-m', 'fast', '-w', 'stop'])
    result['postgres_stopped'] = True
    (work / 'verification.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--postgres-bin', required=True, type=Path)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--key-file', required=True, type=Path,
                        help='File containing only the cloud backup SecretBox key, never included in Git')
    parser.add_argument('--work', required=True, type=Path)
    parser.add_argument('--key-bundle', type=Path,
                        help='Optional encrypted recovery-key bundle, unlocked by --key-file in memory')
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.postgres_bin, args.source, args.key_file, args.work, args.key_bundle), indent=2))
    except Exception as exc:
        print(json.dumps({'verified': False, 'error_type': type(exc).__name__}))
        raise SystemExit(1) from None
