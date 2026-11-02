"""Approved manifest-bound rollout operations. No queue approval or data repair.

Transport diagnostics reuse provider-generated SSH configuration and bounded
direct SSH attempts. Neither exec nor login-shell backup access succeeded during
the October 19 attempt. Existing encryption and temporary-key cleanup are reused;
this utility does not claim to repair the provider's execution failure.
"""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import hashlib

from tools.backup_cloud_snapshot import ROOT, PROJECT, ENVIRONMENT

MANIFEST=ROOT/'docs/monitoring/backlog-source-20261019-r2.json'
DIGEST='689fb07d9666f027c73a9fedbe30fe82ca4f492408a21a940e69894c6e4ae544'


def approved_source():
    if hashlib.sha256(MANIFEST.read_bytes()).hexdigest()!=DIGEST:
        raise ValueError('Approved manifest changed')
    data=json.loads(MANIFEST.read_text())
    stage=Path(data['stage'])
    if any(not (stage/name).is_file() or hashlib.sha256((stage/name).read_bytes()).hexdigest()!=expected
           for name,expected in data['files'].items()):
        raise ValueError('Approved staged source changed')
    return data


def backup():
    approved_source()
    from tools import backup_cloud_snapshot as existing
    original_run=subprocess.run
    captured=io.StringIO()
    def run(args,*pos,**kwargs):
        if isinstance(args,list) and 'ssh' in args and '--identity-file' in args and 'keys' not in args:
            identity=args[args.index('--identity-file')+1]
            config=original_run([os.environ['AHSAN_RAILWAY_BIN'],'ssh','config','--dry-run',
                '--project',PROJECT,'--environment',ENVIRONMENT,'--service','api',
                '--identity-file',identity,'--alias','ahsan-backup'],
                capture_output=True,text=True,timeout=30,check=True,cwd=ROOT)
            # The provider emits a standard OpenSSH block; no persistent ~/.ssh/config edit.
            if 'Host ahsan-backup' not in config.stdout:
                raise ValueError('Provider SSH configuration unavailable')
            with tempfile.TemporaryDirectory(prefix='ahsan-backup-config-') as temp:
                path=Path(temp)/'config'
                path.write_text(config.stdout,encoding='utf-8')
                print(json.dumps({'ssh_config_directives':[line.strip().split(None,1)[0]
                    for line in config.stdout.splitlines() if line.strip() and not line.strip().startswith('#')]}),flush=True)
                invocation=['ssh','-F',str(path),'-tt','-o','BatchMode=yes',
                    '-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=15',
                    '-o','ServerAliveInterval=15','-o','ServerAliveCountMax=2',
                    'ahsan-backup']
                command=args[-1].replace('python -c ','/usr/local/bin/python -c ',1)
                command=command.replace('import base64;exec',
                    'import base64,os,sys;os.chdir("/app");sys.path.insert(0,"/app");exec',1)
                # Use the supported login-shell channel rather than the failing
                # exec channel. Private output remains captured only in memory.
                return original_run(invocation,capture_output=True,text=True,
                    input=command+'\nexit\n',check=True,timeout=120,cwd=ROOT)
        return original_run(args,*pos,**kwargs)
    try:
        subprocess.run=run
        sys.argv=['backup_cloud_snapshot']
        with contextlib.redirect_stdout(captured):existing.main()
    finally:
        subprocess.run=original_run
        # Print only explicitly sanitized existing receipts; never stderr, SSH
        # configuration, credentials, remote data, or encrypted packet bodies.
        for line in captured.getvalue().splitlines():
            try:value=json.loads(line)
            except ValueError:continue
            allowed={k:value[k] for k in ('stage','temporary_backup_access_removed',
                'encrypted','restore_verified','tables','restored_schema_tables','rows','path',
                'ssh_noninteractive_probe','app_working_directory','ssh_config_directives') if k in value}
            if allowed:print(json.dumps(allowed),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation',choices=['backup','source','health','provider-evidence','provider-current'])
    args=parser.parse_args()
    if args.operation=='backup':backup()
    elif args.operation=='provider-current':
        from collections import Counter
        from tools.rollout_conversation_v4 import cli
        raw=cli('logs','--project',PROJECT,'--environment',ENVIRONMENT,'--service','api',
            '--http','--path','/v1/capabilities','--status','502','--since','1h','--lines','10','--json')
        records=[]
        for line in raw.splitlines():
            try:records.append(json.loads(line))
            except ValueError:continue
        categories=Counter()
        summary=[]
        for record in records:
            value=record
            if isinstance(record.get('message'),str):
                try:value={**record,**json.loads(record['message'])}
                except (ValueError,TypeError):pass
            details=str(value.get('responseDetails',''))+' '+str(value.get('upstreamErrors',''))
            for name,terms in {'connection_refused':['connection refused','connection_refused'],
                    'timeout':['timeout','timed out'],'no_healthy_upstream':['no healthy upstream'],
                    'upstream_reset':['reset','disconnect'],'app_not_responding':['failed to respond']}.items():
                if any(term in details.lower() for term in terms):categories[name]+=1
            summary.append({k:value.get(k) for k in ('timestamp','httpStatus','totalDuration','responseTime') if k in value})
        status=json.loads(cli('status','--project',PROJECT,'--environment',ENVIRONMENT,'--json'))
        domain_match=False
        for env in status.get('environments',{}).get('edges',[]):
            for edge in env['node'].get('serviceInstances',{}).get('edges',[]):
                node=edge['node']
                if node.get('serviceId')=='58288c03-0f5e-4311-871a-72fddbe67e97':
                    domain_match=any(v.get('domain')=='api-production-c68a.up.railway.app' for v in node.get('domains',{}).get('serviceDomains',[]))
        print(json.dumps({'recent_capabilities_502_logs':len(records),'upstream_categories':dict(categories),
            'samples':summary,'configured_service_domain_matches':domain_match,'raw_http_logs_printed':False}))
        metrics=json.loads(cli('metrics','--project',PROJECT,'--environment',ENVIRONMENT,'--service','api','--since','30m','--cpu','--memory','--json'))
        # Resource metrics have no personal records; print scalar aggregates only.
        def aggregates(value):
            if isinstance(value,dict):return {k:aggregates(v) for k,v in value.items() if not any(x in k.lower() for x in ('id','domain','address','host','url'))}
            if isinstance(value,list):return [aggregates(v) for v in value[:8]]
            return value if isinstance(value,(int,float,bool)) or value is None else '[label omitted]'
        print(json.dumps({'recent_api_resource_metrics':aggregates(metrics)}))
    elif args.operation=='provider-evidence':
        from collections import Counter
        import re
        from tools.rollout_conversation_v4 import cli
        logs=cli('logs','405f861e-ae83-419f-b090-a19147b26cb6','--project',PROJECT,
            '--environment',ENVIRONMENT,'--service','api','--lines','100','--json')
        records=[]
        for line in logs.splitlines():
            try:records.append(json.loads(line))
            except ValueError:continue
        messages=[str(v.get('message','')) for v in records]
        categories=Counter(name for text in messages for name in re.findall(
            r'\b(?:ModuleNotFoundError|ImportError|OperationalError|ConnectionError|TimeoutError|SyntaxError|PermissionError|KeyError|ValueError|RuntimeError)\b',text))
        print(json.dumps({'deployment_log_lines':len(records),'first_timestamp':records[0].get('timestamp') if records else None,
            'last_timestamp':records[-1].get('timestamp') if records else None,'exception_categories':dict(categories),
            'signals':{name:any(term.lower() in m.lower() for m in messages) for name,term in {
                'startup_complete':'Application startup complete','server_running':'Uvicorn running',
                'shutdown':'Shutting down','killed':'Killed','memory':'out of memory',
                'no_space':'No space left','database_refused':'connection refused','backup_export':'AHSAN_SNAPSHOT'}.items()},
            'raw_messages_printed':False}))
        modules=[]
        for record in records:
            for name in re.findall(r"No module named ['\"]([A-Za-z0-9_.]{1,80})['\"]",str(record.get('message',''))):
                modules.append({'module':name,'timestamp':record.get('timestamp')})
        print(json.dumps({'missing_modules':modules}))
        deployments=json.loads(cli('deployment','list','--project',PROJECT,'--environment',ENVIRONMENT,'--service','api','--limit','1','--json'))
        rows=deployments if isinstance(deployments,list) else deployments.get('deployments',[])
        print(json.dumps({'deployment_metadata_keys':list(rows[0]) if rows else [],
            'metadata_subkeys':list((rows[0].get('meta') or {})) if rows else []}))
        status=json.loads(cli('status','--project',PROJECT,'--environment',ENVIRONMENT,'--json'))
        summaries=[]
        for env in status.get('environments',{}).get('edges',[]):
            for edge in env['node'].get('serviceInstances',{}).get('edges',[]):
                node=edge['node']
                summaries.append({'service_id':node.get('serviceId'),'keys':list(node),
                    'runtime':{k:node.get(k) for k in ('numReplicas','sleepApplication','isSleeping','startCommand','restartPolicyType') if k in node}})
        print(json.dumps({'service_instance_metadata':summaries}))
    elif args.operation=='health':
        import httpx
        from tools.rollout_conversation_v4 import variables
        current=variables('api')
        statuses={};facts={}
        with httpx.Client(base_url='https://api-production-c68a.up.railway.app',
                headers={'Authorization':'Bearer '+current['CORE_SERVICE_SECRET']},timeout=20,follow_redirects=False) as client:
            for path in ['/v1/capabilities','/v1/connections/status','/v1/system/jobs?limit=100','/v1/time-policy']:
                response=client.get(path);statuses[path]=response.status_code
                if response.status_code!=200:continue
                body=response.json()
                if path=='/v1/capabilities':facts['api_build']=body.get('build')
                if path=='/v1/connections/status':
                    worker=next((v for v in body.get('connections',[]) if v.get('integration')=='cloud_worker'),{})
                    facts['worker']={k:worker.get(k) for k in ('status','last_success_at')}
                if path.startswith('/v1/system/jobs'):
                    facts['jobs_sampled']=len(body.get('jobs',[]));facts['jobs_truncated']=body.get('possibly_truncated')
            public=client.get('/v1/capabilities',headers={'Authorization':''})
        print(json.dumps({'http':statuses,'facts':facts,'unauthenticated_capabilities_http':public.status_code}))
    else:
        value=approved_source()
        print(json.dumps({'approved_stage':value['stage'],'files':len(value['files']),'manifest_sha256':DIGEST}))


if __name__=='__main__':
    try:main()
    except BaseException as exc:
        if isinstance(exc,SystemExit) and exc.code==0:raise
        diagnostic={}
        if isinstance(exc,subprocess.CalledProcessError):
            error=str(exc.stderr or '').lower()
            diagnostic={'exit':exc.returncode,'transport':'direct_ssh' if Path(str(exc.cmd[0])).stem=='ssh' else 'provider_cli',
                'signals':{label:any(term in error for term in terms) for label,terms in {
                    'host_key':['host key verification','host identification'],
                    'authorization':['permission denied','authentication failed','unauthorized'],
                    'configuration':['bad configuration','bad owner','bad permissions','identity file','configuration option'],
                    'connection':['timed out','connection refused','could not resolve','connection closed'],
                    'remote_python':['traceback','modulenotfounderror','syntaxerror']}.items()}}
            combined=error+' '+str(exc.stdout or '').lower()
            diagnostic['command_lookup']={name:term in combined for name,term in {
                'not_found':'not found','not_recognized':'not recognized','no_such_file':'no such file',
                'python':'python','shell':'bash:','cannot_execute':'cannot execute'}.items()}
        print(json.dumps({'release_operation_failed':True,'category':type(exc).__name__,'diagnostic':diagnostic}))
        raise SystemExit(1) from None
