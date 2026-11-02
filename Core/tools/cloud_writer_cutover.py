"""Controlled writer handoff evidence; never print credentials or note text.

This operator tool does not activate flags or create device credentials. The
backup step is explicit: it invokes the existing encrypted backup/restore check
and writes only encrypted snapshots plus a content-free acceptance manifest.
"""
from __future__ import annotations

import argparse
import base64
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

import httpx

from ahsan_os.crypto import decrypt_secret, encrypt_secret, read_key, seal, unseal
from ahsan_os.services.cloud_backup import unpack, restore_isolated, decode
from ahsan_os.services.cloud_vault import canonical
from ahsan_os.settings import Settings, get_settings
from tools.cloud_vault_migration import manifest, RECOVERY, BACKUP_KEY
from tools.verify_staging import _load_secrets
from tools.backup_cloud_snapshot import PROJECT, ENVIRONMENT

ROOT = Path(__file__).resolve().parents[1]
BASE = 'https://api-production-c68a.up.railway.app'
OUTPUT = ROOT.parent / 'Backups' / 'cloud-writer-cutover'
MAGIC = b'AHSAN-WRITER-CUTOVER-LOCAL-1\0'
KEY_NAMES = ('CLOUD_VAULT_ENCRYPTION_KEY', 'CLOUD_VAULT_PRIVATE_KEY',
             'CLOUD_VAULT_PUBLIC_KEY', 'CLOUD_BACKUP_ENCRYPTION_KEY', 'CLOUD_VAULT_KEY_ID')


def variables(service):
    result = subprocess.run([os.environ['AHSAN_RAILWAY_BIN'], 'variables',
        '--project', PROJECT, '--environment', ENVIRONMENT, '--service', service,
        '--json'], cwd=ROOT, capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise RuntimeError('deployment_configuration_unavailable')
    return json.loads(result.stdout)


def verify_keys():
    if not BACKUP_KEY.exists() or not RECOVERY.exists():
        raise RuntimeError('existing_recovery_material_required')
    key = read_key(BACKUP_KEY)
    recovery = json.loads(decrypt_secret(RECOVERY.read_bytes(), key))
    api, worker = variables('api'), variables('worker')
    if not all(recovery.get(n) and recovery[n] == api.get(n) == worker.get(n) for n in KEY_NAMES):
        raise RuntimeError('cloud_recovery_configuration_mismatch')
    raw = b'Ahsan OS writer handoff key check; no personal data.'
    ciphertext, checksum = seal(raw, recovery['CLOUD_VAULT_PUBLIC_KEY'])
    if unseal(ciphertext, recovery['CLOUD_VAULT_PRIVATE_KEY']) != raw:
        raise RuntimeError('cloud_keypair_mismatch')
    if hashlib.sha256(raw).hexdigest() != checksum:
        raise RuntimeError('cloud_keypair_checksum_mismatch')
    flags = {s: {n: v.get(n, '').lower() == 'true' for n in (
        'CLOUD_VAULT_ENABLED', 'CLOUD_VAULT_MATERIALIZATION_ENABLED', 'CLOUD_BACKUP_ENABLED')}
        for s, v in [('api', api), ('worker', worker)]}
    if not all(f['CLOUD_VAULT_ENABLED'] and f['CLOUD_BACKUP_ENABLED'] for f in flags.values()):
        raise RuntimeError('cloud_storage_and_backup_required')
    # Keep related ciphertext recovery material inside the encrypted backup only.
    recovery = dict(recovery)
    for name in ('CORE_SERVICE_SECRET','PRIVATE_INDEX_ENCRYPTION_KEY','GOOGLE_TOKEN_ENCRYPTION_KEY'):
        if not api.get(name) or api[name] != worker.get(name):
            raise RuntimeError('related_recovery_configuration_mismatch')
        recovery[name] = api[name]
    return recovery, key, flags


def client():
    return httpx.Client(base_url=BASE,
        headers={'Authorization': 'Bearer ' + _load_secrets()['CORE_SERVICE_SECRET']}, timeout=180)


def safe_status(c):
    r = c.get('/v1/vault/admin/status'); r.raise_for_status(); s = r.json()
    return {k: s[k] for k in ('enabled', 'cloud_writer_enabled', 'backups_enabled', 'stored_bytes', 'cursor')} | {
        'active_device_count': sum(not d['revoked'] for d in s['devices'])}


def preflight():
    _, _, flags = verify_keys()
    with client() as c:
        status = safe_status(c)
        response = c.get('/v1/vault/admin/legacy-envelopes'); response.raise_for_status()
        legacy = len(response.json()['envelopes'])
        caps = c.get('/v1/capabilities'); caps.raise_for_status()
    print(json.dumps({'recovery_keys_match_api_and_worker': True, 'keypair_verified': True,
        'flags': flags, 'live_vault': status, 'pending_legacy_envelopes_first_page': legacy,
        'core_build': caps.json().get('build'), 'mutations_performed': False}))


def user_body(content):
    return re.sub(r'<!-- AHSAN_OS:START .*?-->.*?<!-- AHSAN_OS:END .*?-->', '',
                  content, flags=re.DOTALL).strip()


def backup():
    recovery, local_key, flags = verify_keys()
    settings = get_settings()
    notes, excluded = manifest(settings.vault_path, settings)
    local_root = settings.vault_path.resolve()
    originals = [{'path': p.relative_to(local_root).as_posix(),
        'bytes_b64': base64.b64encode(p.read_bytes()).decode()}
        for p in sorted(local_root.rglob('*')) if p.is_file() and not p.is_symlink()
        and p.resolve().is_relative_to(local_root)]
    legacy_keys = {name:read_key(path) for name,path in (
        ('windows_private',settings.worker_private_key_path),('windows_public',settings.worker_public_key_path))
        if path.exists()}
    if len(legacy_keys)!=2:raise RuntimeError('existing_windows_recovery_keys_required')
    original_payload = canonical({'original_files': originals, 'eligible_notes': notes,
        'cloud_recovery': recovery, 'legacy_keys':legacy_keys, 'flags': flags})
    encrypted_local = MAGIC + encrypt_secret(original_payload, local_key)
    if decrypt_secret(encrypted_local[len(MAGIC):], local_key) != original_payload:
        raise RuntimeError('local_restore_mismatch')
    with client() as c:
        response = c.get('/v1/vault/admin/backup'); response.raise_for_status()
        cloud_payload = response.content
        restored = restore_isolated(cloud_payload, recovery['CLOUD_BACKUP_ENCRYPTION_KEY'])
        data = unpack(cloud_payload, recovery['CLOUD_BACKUP_ENCRYPTION_KEY'])
        status = safe_status(c)
    tables = {name: [{k: decode(v) for k, v in row.items()} for row in rows]
              for name, rows in data['tables'].items()}
    owner_ids = {v['vault_id'] for v in tables['cloud_vaults'] if v['user_id'] == settings.user_id}
    doc_rows = [d for d in tables['vault_documents'] if d['vault_id'] in owner_ids]
    revisions = {(r['document_id'], r['revision']): r for r in tables['vault_revisions']}
    clouds = {}
    for doc in doc_rows:
        row = revisions[(doc['document_id'], doc['revision'])]
        plain = json.loads(decrypt_secret(row['ciphertext'], recovery['CLOUD_VAULT_ENCRYPTION_KEY']))
        if hashlib.sha256(canonical(plain)).hexdigest() != row['checksum']:
            raise RuntimeError('cloud_note_checksum_mismatch')
        clouds[plain['path'].casefold()] = (doc, plain)
    counts = Counter()
    for note in notes:
        match = clouds.get(note['path'].casefold())
        if match is None:
            counts['local_only_notes'] += 1
        elif match[0]['archived']:
            counts['local_matches_cloud_archive'] += 1
        elif note['content'] == match[1]['content']:
            counts['identical_notes'] += 1
        elif user_body(note['content']) == user_body(match[1]['content']):
            counts['generated_section_only_differences'] += 1
        else:
            counts['user_prose_differences'] += 1
    local_paths = {n['path'].casefold() for n in notes}
    counts['cloud_only_active_notes'] = sum(p not in local_paths and not d['archived'] for p, (d, _) in clouds.items())
    pending = [r for r in tables['projection_outbox'] if r['target'] == 'obsidian' and r['status'] != 'completed']
    envelopes = [r for r in tables['encrypted_envelopes'] if r['user_id'] == settings.user_id]
    OUTPUT.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    local_file = OUTPUT / (stamp + '-local.aoswriterbak')
    cloud_file = OUTPUT / (stamp + '-cloud.aosvaultbak')
    with local_file.open('xb') as f: f.write(encrypted_local)
    with cloud_file.open('xb') as f: f.write(cloud_payload)
    summary = {'created_at': stamp, 'local_restore_verified': True,
        'local_original_file_count': len(originals), 'local_eligible_notes': len(notes),
        'excluded_local_files': len(excluded), 'cloud_restore': restored,
        'server_restore_backend': response.headers.get('X-Restore-Backend'),
        'cloud_current_documents': len(doc_rows), 'note_comparison': dict(counts),
        'pending_obsidian_jobs_by_status': dict(Counter(r['status'] for r in pending)),
        'pending_envelopes_by_recipient': dict(Counter(r['recipient_type'] for r in envelopes)),
        'legacy_envelope_states': dict(Counter(r['status'] for r in envelopes if r['recipient_type'] == 'windows')),
        'unresolved_vault_conflicts': sum(not r['resolved_at'] for r in tables['vault_conflicts']),
        'backups': {'local': local_file.name, 'cloud': cloud_file.name},
        'live_vault': status, 'flags_before': flags, 'activated': status['cloud_writer_enabled']}
    (OUTPUT / (stamp + '-acceptance.json')).write_text(json.dumps(summary, indent=2), encoding='utf-8')
    print(json.dumps(summary))


def verify_drive():
    verify_keys()
    with client() as c:
        response = c.post('/v1/vault/admin/backup/verify-drive'); response.raise_for_status()
    print(json.dumps({'encrypted_drive_backup': response.json()}))


def stopped_windows():
    script = r"""
$task = Get-ScheduledTask -TaskName 'Ahsan OS V2 Sync Worker' -ErrorAction Stop
$workers = @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -match '(?i)-m\s+ahsan_os\.windows_worker' })
@{task_disabled=([string]$task.State -eq 'Disabled'); worker_count=$workers.Count} | ConvertTo-Json -Compress
"""
    result = subprocess.run(['powershell.exe', '-NoProfile', '-Command', script],
                            capture_output=True, text=True, timeout=30)
    if result.returncode: raise RuntimeError('windows_writer_state_unavailable')
    status = json.loads(result.stdout)
    if not status['task_disabled'] or status['worker_count']:
        raise RuntimeError('windows_writer_not_quiescent')
    return status


def seed(stamp):
    if not stamp or not re.fullmatch(r'\d{8}T\d{6}Z', stamp):
        raise RuntimeError('explicit_verified_snapshot_required')
    recovery, key, _ = verify_keys()
    stopped_windows()
    local_file = OUTPUT / (stamp + '-local.aoswriterbak')
    payload = local_file.read_bytes()
    if not payload.startswith(MAGIC): raise RuntimeError('unsupported_local_backup')
    local = json.loads(decrypt_secret(payload[len(MAGIC):], key))
    cloud = unpack((OUTPUT / (stamp + '-cloud.aosvaultbak')).read_bytes(), recovery['CLOUD_BACKUP_ENCRYPTION_KEY'])
    tables = {name: [{k: decode(v) for k, v in row.items()} for row in rows]
              for name, rows in cloud['tables'].items()}
    owner_ids = {v['vault_id'] for v in tables['cloud_vaults'] if v['user_id'] == get_settings().user_id}
    revisions = {(r['document_id'], r['revision']): r for r in tables['vault_revisions']}
    clouds = {}
    for doc in tables['vault_documents']:
        if doc['vault_id'] not in owner_ids: continue
        row = revisions[(doc['document_id'], doc['revision'])]
        note = json.loads(decrypt_secret(row['ciphertext'], recovery['CLOUD_VAULT_ENCRYPTION_KEY']))
        if hashlib.sha256(canonical(note)).hexdigest() != row['checksum']:
            raise RuntimeError('cloud_revision_integrity_failure')
        clouds[note['path'].casefold()] = (doc, note)
    from ahsan_os.services.vault_cutover import preserved_merge
    # Validate every comparison before making the first canonical mutation.
    for note in local['eligible_notes']:
        match = clouds.get(note['path'].casefold())
        if match and not match[0]['archived']:
            preserved_merge(note['content'], match[1]['content'])
    counts = Counter()
    with client() as c:
        for note in local['eligible_notes']:
            match = clouds.get(note['path'].casefold())
            identity = hashlib.sha256((note['path']+':'+note['checksum']).encode()).hexdigest()
            if match is None:
                response = c.post('/v1/vault/admin/import', json={'operation_id':'writer-import-'+identity,
                    'kind':'create', 'path':note['path'], 'content':note['content']})
                response.raise_for_status()
                expected = hashlib.sha256(canonical({'path':note['path'],'content':note['content']})).hexdigest()
                if response.json()['checksum'] != expected: raise RuntimeError('import_checksum_mismatch')
                counts['missing_notes_preserved_online'] += 1
            elif match[0]['archived']:
                counts['archived_notes_not_resurrected'] += 1
            elif note['content'] != match[1]['content']:
                body = {'operation_id':'writer-preserve-'+identity, 'document_id':match[0]['document_id'],
                        'base_revision':match[0]['revision'], 'local_content':note['content'], 'confirmed':False}
                response = c.post('/v1/vault/admin/reconcile-generated', json=body); response.raise_for_status()
                preview = response.json()
                if not preview['user_prose_preserved']: raise RuntimeError('preservation_preview_failed')
                response = c.post('/v1/vault/admin/reconcile-generated',json={**body,'confirmed':True})
                response.raise_for_status(); receipt = response.json()
                if not receipt['user_prose_preserved']: raise RuntimeError('preservation_receipt_failed')
                counts['generated_notes_reconciled'] += 1
                counts['missing_generated_blocks_preserved'] += receipt['missing_blocks']
                counts['newer_cloud_blocks_preserved'] += receipt['differing_existing_blocks_preserved']
    result = {'snapshot':stamp,'preservation':dict(counts),'original_local_files_unchanged':True,
              'user_prose_overwritten':False,'writer_activated':False}
    (OUTPUT / (stamp + '-preservation.json')).write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result))


def set_writer(service, enabled):
    _, _, flags = verify_keys()
    stopped_windows()
    if enabled and service=='worker':
        with client() as c:
            if not safe_status(c)['cloud_writer_enabled']:
                raise RuntimeError('api_writer_not_live_yet')
    result = subprocess.run([os.environ['AHSAN_RAILWAY_BIN'], 'variable', 'set',
        'CLOUD_VAULT_MATERIALIZATION_ENABLED', '--stdin', '--project', PROJECT,
        '--environment', ENVIRONMENT, '--service', service, '--skip-deploys'],
        cwd=ROOT, input=('true' if enabled else 'false')+'\n', capture_output=True, text=True, timeout=45)
    if result.returncode: raise RuntimeError('writer_flag_update_failed')
    print(json.dumps({'service':service,'desired_cloud_writer':enabled,'previous_desired_flag':
        flags[service]['CLOUD_VAULT_MATERIALIZATION_ENABLED'],'deployment_still_required':True}))


def handoff_record(stamp):
    if not stamp or not re.fullmatch(r'\d{8}T\d{6}Z', stamp):
        raise RuntimeError('explicit_verified_snapshot_required')
    stopped_windows()
    with client() as c:
        response = c.post('/v1/vault/admin/writer-handoff',json={
            'operation_id':'cutover-'+stamp,'confirmed':True})
        response.raise_for_status(); result=response.json()
    (OUTPUT / (stamp + '-handoff.json')).write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result))


def verify_handoff(stamp):
    if not stamp or not re.fullmatch(r'\d{8}T\d{6}Z', stamp):
        raise RuntimeError('explicit_verified_snapshot_required')
    stopped_windows()
    job_id=json.loads((OUTPUT / (stamp+'-handoff.json')).read_text(encoding='utf-8'))['job_id']
    with client() as c:
        response=c.get('/v1/vault/admin/writer-handoff/'+job_id); response.raise_for_status()
        receipt=response.json()
        status=c.get('/v1/vault/admin/status'); status.raise_for_status(); live=status.json()
    safe={'job_status':receipt['job_status'],'attempts':receipt['attempts'],
        'saved_online':bool(receipt.get('online_receipt') and receipt['online_receipt']['status']=='saved_online'),
        'saved_document_count':len((receipt.get('online_receipt') or {}).get('documents',[])),
        'error_category':receipt.get('error_category'),'windows_writer_stopped':True,
        'cloud_writer_enabled':live['cloud_writer_enabled'],'cloud_cursor':live['cursor'],
        'device_caught_up_count':sum(not d['revoked'] and d['acknowledged_cursor']>=live['cursor'] for d in live['devices']),
        'active_device_count':sum(not d['revoked'] for d in live['devices'])}
    (OUTPUT / (stamp+'-verification.json')).write_text(json.dumps(safe,indent=2),encoding='utf-8')
    print(json.dumps(safe))


def verify_preservation(before, after):
    if not all(s and re.fullmatch(r'\d{8}T\d{6}Z',s) for s in (before,after)):
        raise RuntimeError('explicit_snapshots_required')
    recovery, _, _=verify_keys()
    def load_tables(stamp):
        raw=unpack((OUTPUT/(stamp+'-cloud.aosvaultbak')).read_bytes(),recovery['CLOUD_BACKUP_ENCRYPTION_KEY'])
        return {n:[{k:decode(v) for k,v in r.items()} for r in rows] for n,rows in raw['tables'].items()}
    old,new=load_tables(before),load_tables(after)
    revisions={(r['document_id'],r['revision']):r for r in new['vault_revisions']}
    current={d['document_id']:d for d in new['vault_documents']}
    old_ids={d['document_id'] for d in old['vault_documents']}
    if not old_ids<=set(current):raise RuntimeError('original_document_missing')
    checked=0
    for doc in old['vault_documents']:
        row=next(r for r in old['vault_revisions'] if r['document_id']==doc['document_id'] and r['revision']==doc['revision'])
        original=json.loads(decrypt_secret(row['ciphertext'],recovery['CLOUD_VAULT_ENCRYPTION_KEY']))
        now_doc=current[doc['document_id']]
        now_row=revisions[(doc['document_id'],now_doc['revision'])]
        now=json.loads(decrypt_secret(now_row['ciphertext'],recovery['CLOUD_VAULT_ENCRYPTION_KEY']))
        if user_body(original['content'])!=user_body(now['content']):raise RuntimeError('original_user_prose_changed')
        if doc['archived']!=now_doc['archived']:raise RuntimeError('original_archive_state_changed')
        checked+=1
    envelopes={r['envelope_id']:r for r in new['encrypted_envelopes']}
    comparison={'same_checksum':0,'recipient_changed_same_checksum':0,'missing_with_delivery_receipt':0,'missing_without_receipt':0,'changed_checksum':0}
    for row in old['encrypted_envelopes']:
        current_row=envelopes.get(row['envelope_id'])
        if current_row is None:
            receipt=any(r['source_key']==row['user_id']+':envelope:'+row['envelope_id'] for r in new['vault_materializations'])
            comparison['missing_with_delivery_receipt' if receipt else 'missing_without_receipt']+=1
        elif row['checksum']!=current_row['checksum']:comparison['changed_checksum']+=1
        elif row['recipient_type']!=current_row['recipient_type']:comparison['recipient_changed_same_checksum']+=1
        else:comparison['same_checksum']+=1
    result={'all_original_cloud_documents_present':True,'original_user_prose_verified':checked,
            'archive_states_preserved':True,'legacy_envelope_comparison':comparison}
    (OUTPUT/(after+'-preservation-verification.json')).write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('operation', choices=['preflight', 'backup', 'verify-drive','seed','set-writer','handoff','verify-handoff','verify-preservation'])
    parser.add_argument('--snapshot')
    parser.add_argument('--service',choices=['api','worker'])
    parser.add_argument('--enabled',choices=['true','false'])
    parser.add_argument('--after')
    args = parser.parse_args()
    try:
        if args.operation=='seed':seed(args.snapshot)
        elif args.operation=='set-writer':
            if not args.service or not args.enabled:raise RuntimeError('explicit_service_and_flag_required')
            set_writer(args.service,args.enabled=='true')
        elif args.operation=='handoff':handoff_record(args.snapshot)
        elif args.operation=='verify-handoff':verify_handoff(args.snapshot)
        elif args.operation=='verify-preservation':verify_preservation(args.snapshot,args.after)
        else:{'preflight': preflight, 'backup': backup, 'verify-drive': verify_drive}[args.operation]()
    except Exception as exc:
        print(json.dumps({'failed': True, 'category': type(exc).__name__}))
        raise SystemExit(1)


if __name__ == '__main__': main()
