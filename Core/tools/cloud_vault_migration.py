"""Explicit gated migration; prepare never changes the original Windows vault.

Run as a module from Core. Secrets are supplied in memory/environment, not CLI
arguments, output, ZIPs or plaintext manifests. Import and envelope transfer are
separate operator steps, never an implicit side effect of prepare.
"""
import argparse
import base64
import hashlib
import json
import os
import subprocess
from pathlib import Path
import zipfile
from datetime import datetime,timezone
import httpx
from ahsan_os.crypto import (generate_keypair,generate_symmetric_key,encrypt_secret,
    decrypt_secret,read_key,unseal,seal)
from ahsan_os.settings import get_settings
from ahsan_os.services.cloud_vault import normalize_path,VaultError
from ahsan_os.services.cloud_backup import pack,unpack
from ahsan_os.vault_policy import credential_content

ROOT=Path(__file__).resolve().parents[1]
RECOVERY=ROOT/'data/keys/cloud-vault-recovery.bin'
BACKUP_KEY=ROOT/'data/keys/backup_encryption.key'
OUTPUT=ROOT.parent/'Backups/cloud-vault-migration'
MAGIC=b'AHSAN-VAULT-MIGRATION-1\0'


def manifest(vault,settings=None):
    notes=[];excluded=[]
    for file in sorted(vault.rglob('*')):
        if not file.is_file():continue
        path=file.relative_to(vault).as_posix()
        identifier=hashlib.sha256(path.encode()).hexdigest()
        if file.is_symlink():
            excluded.append({'path_hash':identifier,'reason':'symlink'});continue
        try: normalize_path(path)
        except VaultError:
            excluded.append({'path_hash':identifier,'reason':'excluded_or_unsupported'});continue
        data=file.read_bytes()
        if len(data)>1_048_576:raise ValueError('note_size_limit')
        content=data.decode('utf-8-sig')
        if credential_content(content,settings):
            excluded.append({'path_hash':identifier,'reason':'credential_content'});continue
        notes.append({'path':path,'content':content,'checksum':hashlib.sha256(content.encode()).hexdigest(),
            'bytes':len(content.encode())})
    if sum(n['bytes'] for n in notes)>100*1024*1024:raise ValueError('vault_size_limit')
    return notes,excluded


def prepare():
    settings=get_settings();assert BACKUP_KEY.exists(),'Existing backup key required'
    key=read_key(BACKUP_KEY);OUTPUT.mkdir(parents=True,exist_ok=True)
    if not RECOVERY.exists():
        private,public=generate_keypair()
        keys={'CLOUD_VAULT_ENCRYPTION_KEY':generate_symmetric_key(),'CLOUD_VAULT_PRIVATE_KEY':private,
            'CLOUD_VAULT_PUBLIC_KEY':public,'CLOUD_BACKUP_ENCRYPTION_KEY':generate_symmetric_key(),
            'CLOUD_VAULT_KEY_ID':'cloud-vault-v1'}
        RECOVERY.write_bytes(encrypt_secret(json.dumps(keys).encode(),key))
    # Create an immutable encrypted backup, including paths/checksums inside it.
    notes,excluded=manifest(settings.vault_path,settings)
    timestamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    raw={'created_at':timestamp,'notes':notes,'exclusions':excluded,'legacy_keys':{}}
    # The original offline backup is complete, even for credential/config files
    # intentionally excluded from cloud import. These stay inside encryption.
    root=settings.vault_path.resolve()
    raw['original_files']=[{'path':p.relative_to(settings.vault_path).as_posix(),
        'bytes_b64':base64.b64encode(p.read_bytes()).decode()} for p in sorted(settings.vault_path.rglob('*'))
        if p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(root)]
    for name,path in [('windows_private',settings.worker_private_key_path),('windows_public',settings.worker_public_key_path)]:
        if path.exists():raw['legacy_keys'][name]=read_key(path)
    encrypted=MAGIC+encrypt_secret(json.dumps(raw,ensure_ascii=False).encode(),key)
    backup=OUTPUT/(timestamp+'.aosvaultmigration');backup.write_bytes(encrypted)
    restored=json.loads(decrypt_secret(backup.read_bytes()[len(MAGIC):],key))
    if restored!=raw:raise ValueError('local_vault_restore_mismatch')
    summary={'notes':len(notes),'bytes':sum(n['bytes'] for n in notes),'excluded_files':len(excluded),
        'checksums':[{'path_hash':hashlib.sha256(n['path'].encode()).hexdigest(),'checksum':n['checksum'],'bytes':n['bytes']} for n in notes],
        'encrypted_backup':str(backup),'backup_sha256':hashlib.sha256(encrypted).hexdigest(),
        'local_restore_verified':True,'cloud_imported':False,'windows_sync_disabled':False}
    (OUTPUT/(timestamp+'-manifest.json')).write_text(json.dumps(summary,indent=2),encoding='utf-8')
    plugin=ROOT/'integrations/obsidian-sync';bundle=OUTPUT/'Ahsan OS V2 - Connector Only.zip'
    with zipfile.ZipFile(bundle,'w',zipfile.ZIP_DEFLATED) as archive:
        for name in ('main.js','manifest.json','styles.css'):
            archive.write(plugin/name,'Ahsan OS V2/.obsidian/plugins/ahsan-os-sync/'+name)
    with zipfile.ZipFile(bundle) as archive:
        assert len(archive.namelist())==3 and not any(name.endswith('data.json') for name in archive.namelist())
    print(json.dumps({k:v for k,v in summary.items() if k!='checksums'}))
    print(json.dumps({'connector_zip':str(bundle),'contains_notes':False,'contains_credentials':False}))


def credentials():
    token=os.environ.get('AHSAN_MIGRATION_CORE_TOKEN','')
    if not token:
        from tools.configure_railway_staging import STORE_PATH,_load_or_create_secrets
        assert STORE_PATH.exists(),'Existing credential store required'
        token=_load_or_create_secrets()['CORE_SERVICE_SECRET']
    return token


def import_vault(backup):
    key=read_key(BACKUP_KEY)
    data=json.loads(decrypt_secret(backup.read_bytes()[len(MAGIC):],key))
    settings=get_settings()
    if not settings.public_base_url.startswith('https://'):raise ValueError('HTTPS Core URL required')
    accepted=[]
    with httpx.Client(base_url=settings.public_base_url,headers={'Authorization':'Bearer '+credentials()},timeout=60) as client:
        # Require an independently restored cloud snapshot before real uploads.
        check=client.get('/v1/vault/admin/backup');check.raise_for_status()
        keys=json.loads(decrypt_secret(RECOVERY.read_bytes(),key))
        from ahsan_os.services.cloud_backup import restore_isolated
        restore_isolated(check.content,keys['CLOUD_BACKUP_ENCRYPTION_KEY'])
        (OUTPUT/'verified-pre-import-cloud.aosvaultbak').write_bytes(check.content)
        for note in data['notes']:
            operation=hashlib.sha256(('migration-v1:'+note['path']+':'+note['checksum']).encode()).hexdigest()
            result=client.post('/v1/vault/admin/import',json={'operation_id':operation,'kind':'create','path':note['path'],'content':note['content']})
            if result.status_code!=200:raise ValueError('cloud_import_stopped_without_overwriting')
            receipt=result.json();accepted.append({'path_hash':hashlib.sha256(note['path'].encode()).hexdigest(),**receipt})
            from ahsan_os.services.cloud_vault import canonical
            expected=hashlib.sha256(canonical({'path':normalize_path(note['path']),'content':note['content']})).hexdigest()
            if receipt.get('checksum')!=expected:raise ValueError('cloud_import_checksum_mismatch')
        (OUTPUT/'cloud-import-receipts.json').write_text(json.dumps(accepted,indent=2),encoding='utf-8')
    print(json.dumps({'cloud_imported_notes':len(accepted),'original_vault_unchanged':True}))


def migrate_envelopes():
    settings=get_settings();key=read_key(BACKUP_KEY)
    keys=json.loads(decrypt_secret(RECOVERY.read_bytes(),key))
    if not settings.public_base_url.startswith('https://'):raise ValueError('HTTPS Core URL required')
    private=read_key(settings.worker_private_key_path)
    count=0
    with httpx.Client(base_url=settings.public_base_url,headers={'Authorization':'Bearer '+credentials()},timeout=60) as client:
        response=client.get('/v1/vault/admin/legacy-envelopes');response.raise_for_status()
        for envelope in response.json()['envelopes']:
            plain=unseal(base64.b64decode(envelope['ciphertext_b64']),private)
            if hashlib.sha256(plain).hexdigest()!=envelope['checksum']:raise ValueError('legacy_checksum_mismatch')
            encrypted,checksum=seal(plain,keys['CLOUD_VAULT_PUBLIC_KEY'])
            response=client.post('/v1/vault/admin/migrate-envelope',json={'envelope_id':envelope['envelope_id'],'checksum':checksum,
                'ciphertext_b64':base64.b64encode(encrypted).decode(),'key_id':keys['CLOUD_VAULT_KEY_ID']})
            if response.status_code==409:continue # Unconfirmed saves remain queued, not silently executed.
            response.raise_for_status()
            if response.json()['status']!='saved_online':raise ValueError('cloud_receipt_missing')
            count+=1
    print(json.dumps({'migrated_envelopes':count,'windows_private_key_uploaded':False}))


def configure_disabled():
    """Provision keys only; never activates storage, backup jobs or the writer."""
    key=read_key(BACKUP_KEY);keys=json.loads(decrypt_secret(RECOVERY.read_bytes(),key))
    executable=os.environ.get('AHSAN_RAILWAY_BIN')
    if not executable:raise ValueError('Authenticated Railway executable required')
    values={**keys,'CLOUD_VAULT_ENABLED':'false','CLOUD_VAULT_MATERIALIZATION_ENABLED':'false','CLOUD_BACKUP_ENABLED':'false'}
    for service in ('api','worker'):
        for name,value in values.items():
            result=subprocess.run([executable,'variable','set',name,'--stdin','--service',service,
                '--project','b1490178-c544-4955-870f-dc25288bf7ca','--environment','365c88c6-5a8a-4ca0-a4ed-0790136595dd',
                '--skip-deploys'],input=value+'\n',capture_output=True,text=True,timeout=45)
            if result.returncode:raise ValueError('Cloud key provisioning failed; activation remains disabled')
        print(json.dumps({'service':service,'keys_configured':True,'all_vault_flags_disabled':True}),flush=True)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('operation',choices=['prepare','import','envelopes','configure-disabled'])
    parser.add_argument('--backup',type=Path);args=parser.parse_args()
    try:
        if args.operation=='prepare':prepare()
        elif args.operation=='import':
            if not args.backup:raise ValueError('Explicit encrypted vault backup required')
            import_vault(args.backup)
        elif args.operation=='envelopes':migrate_envelopes()
        else:configure_disabled()
    except Exception as exc:
        # No exception text: it could contain paths, payloads or provider secrets.
        print(json.dumps({'failed':True,'category':type(exc).__name__}));raise SystemExit(1)


if __name__=='__main__':main()
