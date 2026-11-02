"""Owner-approved matched release. Requires a fresh restore-verified recovery anchor."""
import argparse
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from tools.backup_cloud_snapshot import ROOT,PROJECT,ENVIRONMENT
from tools.rollout_conversation_v4 import cli,variables

BUILD='backlog-personal-reliability-v4-20261019'
MANIFEST=ROOT/'docs/monitoring/backlog-personal-source-20261019-r2.json'
DIGEST='b4f964849bacd2cda975c2cc9e4408a5458732f332d53171d4f069f5b0ad6797'


def gates():
    if hashlib.sha256(MANIFEST.read_bytes()).hexdigest()!=DIGEST:raise ValueError('Source approval mismatch')
    source=json.loads(MANIFEST.read_text())
    stage=Path(source['stage'])
    if any(hashlib.sha256((stage/p).read_bytes()).hexdigest()!=h for p,h in source['files'].items()):
        raise ValueError('Runtime source drift')
    backup=json.loads((ROOT/'data/monitoring/live-recovery-backup-20261019.json').read_text())
    if hashlib.sha256(Path(backup['encrypted_backup']).read_bytes()).hexdigest()!=backup['sha256']:
        raise ValueError('Recovery anchor changed')
    if (backup['migration_heads']!=['0013_time_policy'] or not backup['readonly'] or
        not backup['restore'].get('verified_tables') or
        backup.get('postgres_restore',{}).get('restore_backend')!='postgresql_transactional_schema' or
        (datetime.now(timezone.utc)-datetime.fromisoformat(backup['created_at'])).total_seconds()>7200):
        raise ValueError('Fresh restored recovery anchor required')
    return stage,backup


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('service',choices=['worker','api'])
    args=parser.parse_args()
    stage,backup=gates()
    service=args.service
    if service=='worker':
        for name,value in {'WORKER_EXECUTION_MODE':'observe',
            'WORKER_RECOVERY_ACTION_ID':'','WORKER_RECOVERY_FINGERPRINT':''}.items():
            current=variables('worker')
            if current.get(name,'')!=value:
                cli('variable','set',name,'--stdin','--skip-deploys','--json',
                    '--project',PROJECT,'--environment',ENVIRONMENT,'--service','worker',input=value)
        if variables('worker').get('WORKER_EXECUTION_MODE')!='observe':raise ValueError('Observation mode not staged')
    else:
        receipt=json.loads((ROOT/'data/monitoring/live-worker-observe-20261019.json').read_text())
        if (receipt.get('build')!=BUILD or receipt.get('execution_mode')!='observe' or
            receipt.get('queue_processing_enabled') is not False or receipt.get('maintenance_enabled') is not False or
            not receipt.get('fresh')):raise ValueError('Fresh observation-worker evidence required')
        # API-only readiness probe: worker has no HTTP listener and uses the
        # unchanged bundle. No credentials or private files enter either stage.
        api_stage=Path(tempfile.mkdtemp(prefix='ahsan-live-api-'))
        shutil.copytree(stage,api_stage,dirs_exist_ok=True,
            ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        config=api_stage/'railway.toml'
        config.write_text(config.read_text()+'\nhealthcheckPath = "/healthz"\nhealthcheckTimeout = 60\n',encoding='utf-8')
        files={p.relative_to(api_stage).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
            for p in api_stage.rglob('*') if p.is_file()}
        document={'build':BUILD,'stage':str(api_stage),'files':files,
            'base_manifest_sha256':DIGEST,'only_change':'API readiness /healthz; timeout 60 seconds'}
        (ROOT/'docs/monitoring/live-api-source-20261019.json').write_text(json.dumps(document,indent=2))
        stage=api_stage
    result=subprocess.run([os.environ['AHSAN_RAILWAY_BIN'],'up',str(stage),
        '--path-as-root','--project',PROJECT,'--environment',ENVIRONMENT,
        '--service',service,'--detach','--json','--message',BUILD],capture_output=True,text=True,timeout=120)
    if result.returncode:raise RuntimeError('Upload not accepted; provider output withheld')
    rows=json.loads(cli('deployment','list','--project',PROJECT,'--environment',ENVIRONMENT,
        '--service',service,'--limit','1','--json'))
    if not isinstance(rows,list):rows=rows.get('deployments',[])
    record={'service':service,'build':BUILD,'deployment':rows[0]['id'],
        'status':rows[0]['status'],'stage':str(stage),'backup_sha256':backup['sha256'],
        'approved_at':datetime.now(timezone.utc).isoformat(),'normal_processing_enabled':False}
    (ROOT/f'data/monitoring/live-{service}-deployment-20261019.json').write_text(json.dumps(record,indent=2))
    print(json.dumps(record))


if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(json.dumps({'deployment_not_completed':True,'category':type(exc).__name__}));raise SystemExit(1) from None
