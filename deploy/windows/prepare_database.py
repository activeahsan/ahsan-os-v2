"""Create a separate protected desktop database; never start application services."""
import argparse
import getpass
import json
from pathlib import Path
import secrets
import socket
import subprocess
import sys

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'Core'))
sys.path.insert(0, str(Path(__file__).parent))


def prepare(state, postgres_bin, source, key_file):
    from sqlalchemy import create_engine
    from sqlalchemy.engine import URL
    from ahsan_os.crypto import read_key, encrypt_secret
    from materialize_snapshot import restore
    if state.exists():
        raise ValueError('A new runtime directory is required')
    if REPO.resolve() in state.resolve().parents:
        raise ValueError('Database must be outside Git')
    if not source.is_file() or not key_file.is_file():
        raise ValueError('Complete backup and matching key required')
    state.mkdir(parents=True)
    def run(args):
        subprocess.run([str(a) for a in args], check=True, timeout=120,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    run(['icacls', state, '/inheritance:r', '/grant:r',
         getpass.getuser() + ':(OI)(CI)F', 'SYSTEM:(OI)(CI)F'])
    password = secrets.token_urlsafe(48)
    password_file = state / 'initdb-password.tmp'
    data = state / 'postgres-data'
    password_file.write_text(password, encoding='ascii')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    pgctl = postgres_bin / 'pg_ctl.exe'
    started = False
    try:
        try:
            run([postgres_bin / 'initdb.exe', '-D', data, '-U', 'ahsan_host',
                 '--auth=scram-sha-256', '--encoding=UTF8', '--locale=C', '--pwfile', password_file])
        finally:
            password_file.unlink(missing_ok=True)
        started = True
        run([pgctl, '-D', data, '-l', state / 'postgres.log', '-o',
             f'-h 127.0.0.1 -p {port} -c log_statement=none -c log_min_error_statement=panic', '-w', 'start'])
        base = URL.create('postgresql+psycopg', username='ahsan_host', password=password,
                          host='127.0.0.1', port=port, database='postgres')
        admin = create_engine(base, isolation_level='AUTOCOMMIT', hide_parameters=True)
        try:
            with admin.connect() as conn:
                conn.exec_driver_sql('CREATE DATABASE ahsan_desktop_production')
        finally:
            admin.dispose()
        url = base.set(database='ahsan_desktop_production')
        key = read_key(key_file)
        (state / 'database-config.bin').write_bytes(encrypt_secret(json.dumps({
            'DATABASE_URL': url.render_as_string(hide_password=False),
            'postgres_port': port, 'postgres_data': str(data),
            'postgres_bin': str(postgres_bin),
        }).encode(), key))
        engine = create_engine(url, hide_parameters=True)
        try:
            result = restore(engine, source, key)
        finally:
            engine.dispose()
        (state / 'restore-receipt.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    finally:
        if started:
            run([pgctl, '-D', data, '-m', 'fast', '-w', 'stop'])
    return dict(result, postgres_stopped=True, application_services_started=False)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('state', 'postgres-bin', 'source', 'key-file'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(prepare(args.state, args.postgres_bin, args.source, args.key_file)))
    except Exception as exc:
        print(json.dumps({'ok': False, 'category': type(exc).__name__, 'services_started': False}))
        raise SystemExit(1) from None
