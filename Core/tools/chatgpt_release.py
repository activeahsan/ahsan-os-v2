"""Approved code-only connector release; no production record mutations."""
import argparse,json,os,tempfile,shutil,hashlib,subprocess,sys
from pathlib import Path
import httpx
from tools.rollout_conversation_v4 import cli,variables,capture_config
from tools.conversation_quality_release import source_hashes,PROTECTED,BASE
from tools.backup_cloud_snapshot import ROOT,PROJECT,ENVIRONMENT
from tools.verify_staging import _load_secrets
from ahsan_os.crypto import decrypt_secret,read_key

def stage():
    target=Path(tempfile.mkdtemp(prefix='ahsan-chatgpt-release-'))
    for folder in ('ahsan_os','alembic'):
        shutil.copytree(ROOT/folder,target/folder,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    for name in ('Dockerfile','requirements.txt','pyproject.toml','alembic.ini','railway.toml','start_api.sh','start_worker.sh','start_service.sh','vault_actions.py','web.py','conversation_state.py','db.py'):
        shutil.copy2(ROOT/name,target/name)
    manifest=source_hashes(target)
    # Import from the packaged directory, not the developer checkout: otherwise
    # missing legacy compatibility modules can be masked by sys.path.
    check=subprocess.run([sys.executable,'-c','import web,ahsan_os.worker'],cwd=target,
        env={**os.environ,'DATABASE_URL':'sqlite+pysqlite:///:memory:','ENVIRONMENT':'test'},capture_output=True,timeout=30)
    if check.returncode:raise RuntimeError('Packaged entrypoint imports failed')
    path=ROOT/'docs/monitoring/chatgpt-connector-source-20261017.json'
    path.write_text(json.dumps({'stage':str(target),'files':manifest,'root_files':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in target.iterdir() if p.is_file()},'entrypoints_verified_in_isolated_cwd':True},indent=2))
    print(json.dumps({'stage':str(target),'runtime_files':len(manifest),'manifest':str(path)}))

def enable():
    current=variables('api')
    if current.get('OPENAI_MODEL')!='gpt-6-luna' or current.get('OPENAI_MONTHLY_HARD_CEILING_USD')!='5':raise ValueError('Unexpected model/ceiling')
    cli('variable','set','CHATGPT_CONNECTOR_ENABLED','--stdin','--skip-deploys','--json','--project',PROJECT,
        '--environment',ENVIRONMENT,'--service','api',input='true')
    print(json.dumps({'connector_enabled_on_next_api_deploy':True}))

def verify(config):
    before=json.loads(decrypt_secret(Path(config).read_bytes(),read_key(ROOT/'data/keys/backup_encryption.key')))
    now={name:variables(name) for name in ('api','worker')}
    unchanged={name:all(before[name].get(k)==now[name].get(k) for k in PROTECTED) for name in now}
    if not all(unchanged.values()):raise ValueError('Protected configuration drift')
    with httpx.Client(base_url=BASE,headers={'Authorization':'Bearer '+_load_secrets()['CORE_SERVICE_SECRET']},timeout=30) as c:
        caps=c.get('/v1/capabilities');caps.raise_for_status()
        r=c.post('/v1/chatgpt/read',json={'name':'diagnostics','arguments':{}});r.raise_for_status()
        public=c.post('/v1/chatgpt/read',headers={'Authorization':''},json={'name':'diagnostics','arguments':{}})
        if public.status_code!=401:raise ValueError('Unauthorized access was not rejected')
        data=r.json()
        if data['build']!='chatgpt-owner-connector-v1-20261017':raise ValueError('Unexpected API build')
        if data['worker']['build']!=data['build'] or data['worker']['status']!='healthy':raise ValueError('Worker not yet verified')
        result={'protected_configuration_unchanged':unchanged,'public_request_status':public.status_code,'diagnostics':data}
        (ROOT/'docs/monitoring/chatgpt-connector-live-20261017.json').write_text(json.dumps(result,indent=2))
        print(json.dumps(result))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('operation',choices=['stage','config','enable','verify']);p.add_argument('--config');a=p.parse_args()
    if a.operation=='stage':stage()
    elif a.operation=='config':capture_config()
    elif a.operation=='enable':enable()
    else:verify(a.config)
