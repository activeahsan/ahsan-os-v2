"""Rebind copied desktop runtime paths; preserves all keys, flags and timestamps.

Run with host/backup tasks stopped. Does not move data, start services, change
records or activate reminders. Original encrypted config is retained on F:.
"""
import argparse
import json
from pathlib import Path
import shutil
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'Core'))


def rewrite_paths(value,mappings):
    if isinstance(value,dict):return {k:rewrite_paths(v,mappings) for k,v in value.items()}
    if isinstance(value,list):return [rewrite_paths(v,mappings) for v in value]
    if isinstance(value,str):
        for old,new in mappings:
            if value.lower()==old.lower() or value.lower().startswith(old.lower()+'\\') or value.lower().startswith(old.lower()+'/'):
                return new+value[len(old):]
    return value


def relocate(manifest_path,mappings):
    from ahsan_os.crypto import read_key,decrypt_secret,encrypt_secret
    manifest=json.loads(manifest_path.read_text(encoding='utf-8'))
    state=manifest_path.parent.resolve()
    if state.drive.lower()!='f:':raise ValueError('Expected staged F: runtime')
    def rewrite(value):return rewrite_paths(value,mappings)
    updated=rewrite(manifest)
    key=read_key(Path(updated['key_file']))
    config_path=Path(updated['config_ciphertext'])
    config=json.loads(decrypt_secret(config_path.read_bytes(),key))
    before=state/'before-drive-f-runtime-config.bin'
    if before.exists():raise ValueError('Relocation already attempted; inspect before retry')
    shutil.copy2(config_path,before)
    shutil.copy2(manifest_path,state/'before-drive-f-host.json')
    config_path.write_bytes(encrypt_secret(json.dumps(rewrite(config)).encode(),key))
    database=state/'database-config.bin'
    if database.exists():
        shutil.copy2(database,state/'before-drive-f-database-config.bin')
        values=json.loads(decrypt_secret(database.read_bytes(),key))
        database.write_bytes(encrypt_secret(json.dumps(rewrite(values)).encode(),key))
    for name in ('backup-status.json','status.json'):
        path=state/name
        if path.exists():path.write_text(json.dumps(rewrite(json.loads(path.read_text())),indent=2),encoding='utf-8')
    manifest_path.write_text(json.dumps(updated,indent=2),encoding='utf-8')
    return {'paths_rebound':True,'worker_enabled_preserved':updated['worker_enabled'],
        'worker_effective_at_preserved':updated['worker_effective_at'],'public_url_preserved':updated['public_url']}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--manifest',required=True,type=Path)
    p.add_argument('--mapping',nargs=2,action='append',required=True,metavar=('OLD','NEW'));a=p.parse_args()
    try:print(json.dumps(relocate(a.manifest,a.mapping)))
    except Exception as exc:
        print(json.dumps({'ok':False,'category':type(exc).__name__}));raise SystemExit(1) from None
