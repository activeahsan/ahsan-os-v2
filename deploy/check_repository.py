"""Inspect tracked/source files without displaying credential values."""
import argparse
import base64
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IGNORE = {'.git', '.venv', 'node_modules', '__pycache__', '.pytest_cache', '.next',
          '.vinext', '.wrangler', '.sites-runtime', 'runtime', 'data', 'dist', 'build'}
FORBIDDEN = {'.key', '.pem', '.pfx', '.bin', '.sqlite', '.sqlite3', '.db', '.dump',
             '.aosbak', '.aosvaultbak', '.aosvaultmigration', '.log'}
PATTERNS = {
    'openai_key': rb'\bsk-(?:proj-)?[A-Za-z0-9_-]{24,}',
    'github_token': rb'\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})',
    'telegram_token': rb'\b[0-9]{8,15}:[A-Za-z0-9_-]{30,}',
    'google_secret': rb'\bGOCSPX-[A-Za-z0-9_-]{20,}',
    'private_key': rb'-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----',
}


def known_secrets(core):
    if not core:
        return []
    from dotenv import dotenv_values
    from nacl.secret import SecretBox
    values = []

    def collect(obj):
        if isinstance(obj, dict):
            for key, value in obj.items():
                if isinstance(value, (dict, list)):
                    collect(value)
                elif (not key.upper().endswith(('_PATH', '_DOMAIN', '_ID'))
                      and any(x in key.upper() for x in ('SECRET', 'TOKEN', 'PRIVATE_KEY', 'ENCRYPTION_KEY', 'API_KEY', 'PASSWORD', 'DATABASE_URL'))
                      and isinstance(value, str) and len(value) >= 16 and '${{' not in value):
                    values.append(value.encode())
        elif isinstance(obj, list):
            for value in obj:
                collect(value)

    collect(dict(dotenv_values(core / '.env')))
    collect(dict(dotenv_values(core.parent / 'Dashboard/.dev.vars')))
    keypath = core / 'data/keys/backup_encryption.key'
    if keypath.exists():
        keytext = keypath.read_text().strip()
        values.append(keytext.encode())
        box = SecretBox(base64.urlsafe_b64decode(keytext))
        candidates = list((core.parent / 'Backups/cloud-snapshots').glob('pre-contract4-config-*.bin'))
        if candidates:
            collect(json.loads(box.decrypt(sorted(candidates)[-1].read_bytes())))
        for captured in (core.parent / 'DesktopHost/recovery').glob('runtime-config-*.bin'):
            collect(json.loads(box.decrypt(captured.read_bytes())))
        for name in ('runtime-config.bin','database-config.bin'):
            captured=core.parent/'DesktopHost/production'/name
            if captured.exists():collect(json.loads(box.decrypt(captured.read_bytes())))
        for name in ('cloud-vault-recovery.bin',):
            p = core / 'data/keys' / name
            if p.exists():
                collect(json.loads(box.decrypt(p.read_bytes())))
    for path in (core / 'data/keys').glob('*.key'):
        values.append(path.read_bytes().strip())
    return list(set(v for v in values if len(v) >= 16))


def scan(core=None):
    secrets = known_secrets(core)
    findings = []
    count = 0
    for path in ROOT.rglob('*'):
        rel = path.relative_to(ROOT)
        retained_build_sources={'Dashboard/build/sites-vite-plugin.ts','Dashboard/build/sites-vite-plugin.LICENSE'}
        if not path.is_file() or (any(part in IGNORE for part in rel.parts) and rel.as_posix() not in retained_build_sources):
            continue
        count += 1
        if path.suffix.lower() in FORBIDDEN or (path.name.startswith('.env') and path.name != '.env.example') or path.name.startswith('.dev.vars'):
            findings.append({'path': rel.as_posix(), 'reason': 'forbidden_state_file'})
            continue
        raw = path.read_bytes()
        if any(value in raw for value in secrets):
            findings.append({'path': rel.as_posix(), 'reason': 'known_private_credential'})
        for label, pattern in PATTERNS.items():
            if re.search(pattern, raw):
                findings.append({'path': rel.as_posix(), 'reason': label})
    return {'files_checked': count, 'known_secret_values_checked': len(secrets), 'findings': findings}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--private-core', type=Path)
    args = parser.parse_args()
    result = scan(args.private_core)
    print(json.dumps(result, indent=2))
    raise SystemExit(bool(result['findings']))
