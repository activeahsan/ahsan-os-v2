"""Prepare encrypted desktop configuration from recovered deployment secrets.

Starts nothing. Worker activation remains closed until separately selected.
"""
import argparse
from datetime import datetime,timedelta,timezone
import json
from pathlib import Path
import shutil
import socket
import sys

REPO=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(REPO/'Core'))


def configure(state,source_config,source_key,archive,public_url):
    from ahsan_os.crypto import read_key,decrypt_secret,encrypt_secret
    from ahsan_os.settings import Settings
    receipt=state/'restore-receipt.json'
    if not json.loads(receipt.read_text())['exact_committed_readback']:
        raise ValueError('Verified restored database required')
    manifest_path=state/'host.json'
    if manifest_path.exists():raise ValueError('Refusing to replace an existing runtime manifest')
    if not public_url.startswith('https://'):
        raise ValueError('HTTPS production URL required')
    key=read_key(source_key)
    recovered=json.loads(decrypt_secret(source_config.read_bytes(),key))
    database=json.loads(decrypt_secret((state/'database-config.bin').read_bytes(),key))
    key_file=state/'host-encryption.key'
    shutil.copyfile(source_key,key_file)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));api_port=sock.getsockname()[1]
    now=datetime.now(timezone.utc)
    # No worker or maintenance is allowed until final prospective cutover.
    config={role:dict(recovered[role]) for role in ('api','worker')}
    for role,values in config.items():
        # Preserve the deployment's environment name: the existing live bot is
        # intentionally selected through its staging-token configuration.
        values.update(DATABASE_URL=database['DATABASE_URL'],
            PUBLIC_BASE_URL=public_url,CORE_API_URL=public_url,
            GOOGLE_OAUTH_REDIRECT_URI=public_url+'/oauth/google/callback',
            VAULT_PATH=str(state/'vault'),
            GOOGLE_TOKEN_PATH=str(state/'oauth/google-token.json'),
            WORKER_JOBS_NOT_BEFORE=now.isoformat(),
            WORKER_EXECUTION_MODE='normal',PYTHONDONTWRITEBYTECODE='1')
        allowed={field.upper() for field in Settings.model_fields}
        allowed.update({'TIMEZONE','OPERATIONAL_TIMEZONE'})
        config[role]={k:str(v) for k,v in values.items() if k in allowed or k=='PYTHONDONTWRITEBYTECODE'}
        import os
        previous=os.environ.copy()
        try:
            os.environ.clear();os.environ.update(config[role])
            settings=Settings(_env_file=None);settings.validate_for_cloud()
        finally:
            os.environ.clear();os.environ.update(previous)
    (state/'runtime-config.bin').write_bytes(encrypt_secret(json.dumps(config).encode(),key))
    manifest={**{k:database[k] for k in ('postgres_bin','postgres_port','postgres_data')},
        'api_port':api_port,'key_file':str(key_file),'restore_receipt':str(receipt),
        'source_archive':str(archive),'config_ciphertext':str(state/'runtime-config.bin'),
        'desktop_activation_approved':True,'worker_enabled':False,
        'discord_gateway_enabled':config['worker'].get('NOTIFICATION_CHANNEL')=='discord',
        'worker_effective_at':(now+timedelta(days=1)).isoformat(),'public_url':public_url}
    manifest_path.write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    return {'prepared':True,'worker_enabled':False,'api_port':api_port,'config_validated':True}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('state','source-config','source-key','archive'):p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--public-url',required=True)
    a=p.parse_args()
    try:print(json.dumps(configure(a.state,a.source_config,a.source_key,a.archive,a.public_url)))
    except Exception as exc:
        print(json.dumps({'ok':False,'category':type(exc).__name__}));raise SystemExit(1) from None
