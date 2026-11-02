"""Provision a stable private-index key without exposing it or switching writers."""
import json,os,subprocess
from ahsan_os.crypto import decrypt_secret,encrypt_secret,read_key,generate_symmetric_key
from tools.cloud_vault_migration import RECOVERY,BACKUP_KEY


def main():
    executable=os.environ['AHSAN_RAILWAY_BIN']
    recovery_key=read_key(BACKUP_KEY)
    saved=json.loads(decrypt_secret(RECOVERY.read_bytes(),recovery_key))
    current=[]
    for service in ('api','worker'):
        result=subprocess.run([executable,'variable','list','--service',service,
            '--environment','365c88c6-5a8a-4ca0-a4ed-0790136595dd','--json'],capture_output=True,text=True,timeout=35)
        if result.returncode:raise ValueError('Configuration unavailable')
        values=json.loads(result.stdout)
        if values.get('PRIVATE_INDEX_ENCRYPTION_KEY'):current.append(values['PRIVATE_INDEX_ENCRYPTION_KEY'])
    if len(set(current))>1:raise ValueError('Existing private-index keys disagree; rotation prohibited')
    key=saved.get('PRIVATE_INDEX_ENCRYPTION_KEY') or (current[0] if current else generate_symmetric_key())
    if current and key!=current[0]:raise ValueError('Existing recovery key disagrees; rotation prohibited')
    saved['PRIVATE_INDEX_ENCRYPTION_KEY']=key
    RECOVERY.write_bytes(encrypt_secret(json.dumps(saved).encode(),recovery_key))
    assert json.loads(decrypt_secret(RECOVERY.read_bytes(),recovery_key))==saved
    for service in ('api','worker'):
        for name,value in [('PRIVATE_INDEX_ENCRYPTION_KEY',key),('PRIVATE_RECALL_ENABLED','true')]:
            result=subprocess.run([executable,'variable','set',name,'--stdin','--service',service,
                '--project','b1490178-c544-4955-870f-dc25288bf7ca',
                '--environment','365c88c6-5a8a-4ca0-a4ed-0790136595dd','--skip-deploys'],
                input=value+'\n',capture_output=True,text=True,timeout=35)
            if result.returncode:raise ValueError('Configuration update unavailable')
    print(json.dumps({'private_recall_configured':True,'recovery_copy_verified':True,'writer_flags_unchanged':True}))


if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(json.dumps({'failed':True,'category':type(exc).__name__}));raise SystemExit(1)
