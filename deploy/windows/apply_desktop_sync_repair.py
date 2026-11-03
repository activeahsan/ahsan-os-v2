"""Apply the owner's desktop repair; preserve records, schedules and rollback config."""
import argparse
import json
import os
from pathlib import Path
import shutil
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'Core'))
from host import load


def apply(path):
    from ahsan_os.crypto import encrypt_secret
    from ahsan_os.settings import Settings
    manifest,state,config,key=load(path)
    rollback=state/'before-sync-repair-20261103'
    if rollback.exists():raise ValueError('Repair already prepared; inspect before retry')
    if shutil.disk_usage(state).free<5*1024**3:raise ValueError('Insufficient free disk headroom')
    rollback.mkdir()
    shutil.copy2(path,rollback/'host.json')
    config_path=Path(manifest['config_ciphertext'])
    shutil.copy2(config_path,rollback/'runtime-config.bin')
    bridge_home=Path(os.environ['LOCALAPPDATA'])/'AhsanOSDigitalBridge'
    shutil.copy2(bridge_home/'bridge.py',rollback/'bridge.py')
    import winreg
    startup=r'Software\Microsoft\Windows\CurrentVersion\Run'
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,startup,0,winreg.KEY_READ|winreg.KEY_SET_VALUE) as entry:
        try:
            old,kind=winreg.QueryValueEx(entry,'AhsanOSDigitalBridge')
        except FileNotFoundError:old=None;kind=None
        (rollback/'bridge-startup.json').write_text(json.dumps({'value':old,'kind':kind}),encoding='utf-8')
        if old is not None:winreg.DeleteValue(entry,'AhsanOSDigitalBridge')
    source=Path(__file__).resolve().parents[2]/'Core/integrations/activitywatch/bridge.py'
    content=source.read_text(encoding='utf-8')
    original="API='https://api-production-c68a.up.railway.app'"
    if content.count(original)!=1:raise ValueError('Unexpected bridge source')
    content=content.replace(original,'API='+repr(manifest['public_url'].rstrip('/')))
    # Existing paired DPAPI config, cursor, policy, buffer and cadence are untouched.
    (bridge_home/'bridge.py').write_text(content,encoding='utf-8')
    shutil.copy2(bridge_home/'runtime.json',rollback/'runtime.json')
    python=Path(__file__).resolve().parents[2]/'Core/.venv/Scripts/python.exe'
    (bridge_home/'runtime.json').write_text(json.dumps({'python':str(python),'pythonw':str(python.with_name('pythonw.exe'))}),encoding='utf-8')
    for role in ('api','worker'):
        config[role]['OPENAI_API_ENABLED']='false'
        config[role]['OPENAI_API_KEY']=''
        config[role]['CLOUD_VAULT_STORAGE_LIMIT_BYTES']=str(1024**3)
        previous=os.environ.copy()
        try:
            os.environ.update(config[role]);Settings(_env_file=None).validate_for_cloud()
        finally:
            os.environ.clear();os.environ.update(previous)
    manifest['digital_bridge_path']=str(bridge_home/'bridge.py')
    config_path.with_suffix('.tmp').write_bytes(encrypt_secret(json.dumps(config).encode(),key))
    config_path.with_suffix('.tmp').replace(config_path)
    path.write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    # Correct only the obsolete quota alarm. This is not a successful sync receipt.
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from ahsan_os.models import ConnectionStatus
    from ahsan_os.vault_models import CloudVault
    from sqlalchemy import select
    engine=create_engine(config['api']['DATABASE_URL'],hide_parameters=True)
    try:
        with Session(engine) as session:
            used=sum(v.stored_bytes for v in session.scalars(select(CloudVault)))
            row=session.get(ConnectionStatus,'cloud_vault')
            if used+1048576<1024**3 and row and row.failure_category=='vault_storage_limit_uploads_paused':
                row.status='configured';row.failure_category=None;row.manual_intervention_required=False
                row.details={**row.details,'quota_reconfigured':True,'stored_bytes':used,
                    'storage_limit_bytes':1024**3,'sync_verified':False}
            session.commit()
    finally:engine.dispose()
    return {'paid_api_enabled':False,'vault_limit_bytes':1024**3,
        'bridge_supervised':True,'schedules_unchanged':True,'rollback_directory':str(rollback)}


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--manifest',type=Path,required=True);a=p.parse_args()
    try:print(json.dumps(apply(a.manifest)))
    except Exception as exc:
        print(json.dumps({'ok':False,'category':type(exc).__name__}));raise SystemExit(1) from None
