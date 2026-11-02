"""Narrow, content-free deployment checks. Never emit variables or private rows."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import os
import httpx
from ahsan_os.crypto import decrypt_secret,read_key
from ahsan_os.services.conversation_contract import BUILD
from tools.backup_cloud_snapshot import ROOT,PROJECT,ENVIRONMENT
from tools.rollout_conversation_v4 import cli,variables
from tools.verify_staging import _load_secrets

BASE='https://api-production-c68a.up.railway.app'
PROTECTED=('DATABASE_URL','CORE_SERVICE_SECRET','GOOGLE_TOKEN_ENCRYPTION_KEY',
    'CLOUD_VAULT_ENCRYPTION_KEY','CLOUD_VAULT_PRIVATE_KEY','CLOUD_VAULT_PUBLIC_KEY',
    'CLOUD_BACKUP_ENCRYPTION_KEY','CLOUD_VAULT_MATERIALIZATION_ENABLED','CLOUD_BACKUP_ENABLED',
    'OPENAI_MODEL','OPENAI_MONTHLY_HARD_CEILING_USD','CALENDAR_DAY_EFFECTIVE_AT',
    'REPORTING_TIMEZONE','REPORT_PUBLICATION_HOUR','PROACTIVE_ANOMALIES_ENABLED',
    'CONVERSATION_ENCRYPTION_KEY','CONVERSATION_ENCRYPTION_KEY_ID',
    'OPENAI_REASONING_EFFORT',
    'TELEGRAM_QUEUED_INTAKE_ENABLED','TELEGRAM_CONTEXTUAL_CONVERSATION_ENABLED')


def source_hashes(root):
    paths=[p for folder in ('ahsan_os','alembic') for p in (root/folder).rglob('*.py')]
    return {p.relative_to(root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(paths) if '__pycache__' not in p.parts}


def stage_check(path):
    stage=Path(path).resolve()
    expected=source_hashes(ROOT);actual=source_hashes(stage)
    different=sorted(k for k in set(expected)|set(actual) if expected.get(k)!=actual.get(k))
    if different:raise ValueError('Stage does not match the verified source')
    if (stage/'.env').exists() or (stage/'data').exists():raise ValueError('Stage includes private runtime files')
    print(json.dumps({'stage_matches':True,'application_migration_files':len(actual),
        'manifest_sha256':hashlib.sha256(json.dumps(actual,sort_keys=True).encode()).hexdigest()}))


def deployment_status(service):
    data=json.loads(cli('deployment','list','--project',PROJECT,'--environment',ENVIRONMENT,
        '--service',service,'--limit','3','--json'))
    rows=data if isinstance(data,list) else data.get('deployments',[])
    result=[{k:r.get(k) for k in ('id','status','createdAt')} for r in rows]
    print(json.dumps({'service':service,'deployments':result}))


def deploy(service,path):
    stage_check(path)
    result=subprocess.run([os.environ['AHSAN_RAILWAY_BIN'],'up',str(Path(path).resolve()),
        '--path-as-root','--project',PROJECT,'--environment',ENVIRONMENT,'--service',service,
        '--detach','--json','--message',BUILD],capture_output=True,text=True,timeout=120)
    if result.returncode:raise RuntimeError('Deployment upload failed')
    print(json.dumps({'service':service,'upload_accepted':True,'build':BUILD}))
    deployment_status(service)


def verify(config,require_new):
    before=json.loads(decrypt_secret(Path(config).read_bytes(),read_key(ROOT/'data/keys/backup_encryption.key')))
    current={name:variables(name) for name in ('api','worker')}
    unchanged={name:all(before[name].get(k)==current[name].get(k) for k in PROTECTED) for name in current}
    if not all(unchanged.values()):raise ValueError('Protected deployment configuration drift')
    with httpx.Client(base_url=BASE,headers={'Authorization':'Bearer '+_load_secrets()['CORE_SERVICE_SECRET']},timeout=30) as client:
        def read(path):
            response=client.get(path);response.raise_for_status();return response.json()
        caps=read('/v1/capabilities');connections=read('/v1/connections/status')
        worker=next(x for x in connections['connections'] if x['integration']=='cloud_worker')
        jobs=read('/v1/system/jobs?limit=100')
        categories={}
        for job in jobs['jobs']:
            key=':'.join(str(job.get(k)) for k in ('target','status','error_category'))
            categories[key]=categories.get(key,0)+1
        diagnostics=read('/v1/system/telegram')
        public=client.get('/v1/capabilities',headers={'Authorization':''})
        data={'configuration_unchanged':unchanged,
            'model':current['api'].get('OPENAI_MODEL'),'monthly_ceiling':current['api'].get('OPENAI_MONTHLY_HARD_CEILING_USD'),
            'api_build':caps.get('build'),'api_conversation_contract':caps.get('conversation_contract'),
            'worker_status':worker['status'],'worker_last_success':worker.get('last_success_at'),
            'worker_build':worker.get('details',{}).get('build'),
            'diagnostic_access':caps.get('conversation_diagnostics_enabled'),
            'natural_batch_confirmation':caps.get('natural_batch_confirmation_enabled'),
            'worker_diagnostic_access':worker.get('details',{}).get('conversation_diagnostics_enabled'),
            'worker_natural_batch_confirmation':worker.get('details',{}).get('natural_batch_confirmation_enabled'),
            'worker_conversation_contract':worker.get('details',{}).get('conversation_contract'),
            'contract_version':caps.get('contract_version'),'private_recall_in_dashboard':caps.get('private_recall_in_dashboard'),
            'unauthenticated_capabilities_http':public.status_code,
            'anomaly_outreach':worker.get('details',{}).get('anomaly_outreach_enabled'),
            'queue_categories':categories,'queue_possibly_truncated':jobs.get('possibly_truncated'),
            'telegram':{k:diagnostics.get(k) for k in ('provider_reachable','webhook_matches','pending_update_count',
                'last_error_present','queued_intake_enabled','contextual_conversation_enabled')},
            'time_policy':read('/v1/time-policy')}
    if require_new:
        if data['api_build']!=BUILD or data['worker_build']!=BUILD or data['worker_status']!='healthy':
            raise ValueError('New build or healthy worker is not yet verified')
        for key in ('api_conversation_contract','worker_conversation_contract'):
            expected={'version':2,'semantic_notes':True,'semantic_journals':True,
                'dialogue_context':True,'natural_checkin_ack':True,'model_round_limit':3,'tool_call_limit':6}
            if data[key]!=expected:raise ValueError('Conversation features or limits not verified')
        if public.status_code not in {401,403}:raise ValueError('Owner-only endpoint became accessible')
    print(json.dumps(data))


def main():
    parser=argparse.ArgumentParser();sub=parser.add_subparsers(dest='operation',required=True)
    stage=sub.add_parser('stage');stage.add_argument('path')
    status=sub.add_parser('status');status.add_argument('service',choices=['api','worker'])
    upload=sub.add_parser('deploy');upload.add_argument('service',choices=['api','worker']);upload.add_argument('path')
    check=sub.add_parser('verify');check.add_argument('config');check.add_argument('--require-new',action='store_true')
    args=parser.parse_args()
    if args.operation=='stage':stage_check(args.path)
    elif args.operation=='status':deployment_status(args.service)
    elif args.operation=='deploy':deploy(args.service,args.path)
    else:verify(args.config,args.require_new)


if __name__=='__main__':
    try:main()
    except Exception as error:
        print(json.dumps({'release_check_failed':True,'category':type(error).__name__}));raise SystemExit(1)
