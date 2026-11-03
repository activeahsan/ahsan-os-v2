"""Single-instance desktop supervisor. Runtime secrets/state stay outside Git.

Only starts from a verified restore receipt. Child output is suppressed; bounded
operational logs contain component names, timestamps and exit codes only.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

REPO=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(REPO/'Core'))


def load(manifest_path):
    from ahsan_os.crypto import read_key,decrypt_secret
    from ahsan_os.services.stream_backup import digest_file
    manifest=json.loads(manifest_path.read_text(encoding='utf-8'))
    state=manifest_path.parent.resolve()
    if state==REPO.resolve() or REPO.resolve() in state.parents:
        raise ValueError('Runtime state must remain outside the repository')
    receipt=json.loads(Path(manifest['restore_receipt']).read_text(encoding='utf-8'))
    if not receipt.get('exact_committed_readback') or receipt.get('source_sha256')!=digest_file(manifest['source_archive']):
        raise ValueError('Exact committed restore verification is required')
    if not manifest.get('desktop_activation_approved'):
        raise ValueError('Desktop activation gate is closed')
    key=read_key(Path(manifest['key_file']))
    secrets=json.loads(decrypt_secret(Path(manifest['config_ciphertext']).read_bytes(),key))
    return manifest,state,secrets,key


def log(state,component,event,code=None):
    path=state/'host.log'
    if path.exists() and path.stat().st_size>1024*1024:
        path.replace(state/'host.previous.log')
    row={'at':datetime.now(timezone.utc).isoformat(),'component':component,'event':event}
    if code is not None:row['exit_code']=code
    with path.open('a',encoding='utf-8') as output:output.write(json.dumps(row)+'\n')


def pg_control(manifest,state,operation):
    data=Path(manifest['postgres_data']).resolve()
    if state not in data.parents:
        raise ValueError('Managed PostgreSQL data must be inside protected runtime state')
    args=[str(Path(manifest['postgres_bin'])/'pg_ctl.exe'),'-D',str(data)]
    if operation=='start':
        args+=['-l',str(state/'postgres.log'),'-o',
            '-h 127.0.0.1 -p '+str(manifest['postgres_port'])+
            ' -c log_statement=none -c log_min_error_statement=panic -c log_error_verbosity=terse','-w','start']
    elif operation=='stop':args+=['-m','fast','-w','stop']
    else:args+=['status']
    return subprocess.run(args,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=90,
                          creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0).returncode


def backup(manifest,state,config,key):
    from sqlalchemy import create_engine
    from ahsan_os.services.stream_backup import write_snapshot,frames
    import msvcrt
    destination=state/'backups';destination.mkdir(exist_ok=True)
    # Task Scheduler prevents overlapping tasks; this lock also covers manual runs.
    with (state/'backup.lock').open('a+b') as handle:
        if handle.tell()==0:handle.write(b'1');handle.flush()
        handle.seek(0);msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
        status_path=state/'backup-status.json'
        previous=json.loads(status_path.read_text()) if status_path.exists() else {}
        attempted=datetime.now(timezone.utc).isoformat()
        path=destination/('desktop-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')+'.aosvaultbak')
        partial=path.with_suffix(path.suffix+'.partial')
        engine=None
        try:
            engine=create_engine(config['api']['DATABASE_URL'],hide_parameters=True)
            info=write_snapshot(engine,partial,key,batch_rows=32)
            for _ in frames(partial,key):pass
            partial.rename(path)
            result={**info,'path':str(path),'authenticated_footer':True,'completed_at':datetime.now(timezone.utc).isoformat()}
            status={'state':'completed','attempted_at':attempted,'last_success':result}
            log(state,'backup','authenticated_complete')
        except Exception as exc:
            status={'state':'failed','attempted_at':attempted,'failure_category':type(exc).__name__,
                    **({'last_success':previous['last_success']} if previous.get('last_success') else {})}
            log(state,'backup','failed')
            raise
        finally:
            if engine is not None:engine.dispose()
            temp=state/'backup-status.tmp'
            temp.write_text(json.dumps(status,indent=2),encoding='utf-8');temp.replace(status_path)
        return result


def run(manifest,state,config):
    import msvcrt
    handle=(state/'host.lock').open('a+b')
    if handle.tell()==0:handle.write(b'1');handle.flush()
    handle.seek(0)
    msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
    (state/'stop.request').unlink(missing_ok=True)
    children={}
    pg_started=False
    try:
        if pg_control(manifest,state,'status')!=0 and pg_control(manifest,state,'start'):
            raise RuntimeError('Managed PostgreSQL failed to start')
        # A controller crash leaves PostgreSQL running. Authenticate and verify
        # its exact data directory before adopting it; never stop another cluster.
        from sqlalchemy import create_engine,text
        engine=create_engine(config['api']['DATABASE_URL'],hide_parameters=True)
        try:
            with engine.connect() as conn:
                actual=Path(conn.execute(text('SHOW data_directory')).scalar_one()).resolve()
                if actual!=Path(manifest['postgres_data']).resolve():
                    raise RuntimeError('PostgreSQL ownership verification failed')
        finally:engine.dispose()
        pg_started=True
        from process_lifetime import bind_controller
        bind_controller()
        last_start={}
        worker_after=datetime.fromisoformat(manifest['worker_effective_at'])
        if worker_after.tzinfo is None:raise ValueError('Aware worker activation timestamp required')
        python=str(REPO/'Core/.venv/Scripts/python.exe')
        commands={'api':[python,'-m','uvicorn','ahsan_os.api:app','--host','127.0.0.1',
            '--port',str(manifest['api_port']),'--no-access-log'],
            'worker':[python,'-m','ahsan_os.worker'],
            'discord':[python,'-m','ahsan_os.discord_gateway']}
        bridge=manifest.get('digital_bridge_path')
        if bridge:
            bridge=Path(bridge).resolve()
            expected=Path(os.environ['LOCALAPPDATA'])/'AhsanOSDigitalBridge'/'bridge.py'
            if bridge!=expected.resolve() or not bridge.is_file():raise ValueError('Unexpected digital bridge path')
            commands['digital']=[python,str(bridge),'run']
        while not (state/'stop.request').exists():
            for role,args in commands.items():
                if role=='worker' and not manifest.get('worker_enabled',False):continue
                if role=='discord' and not manifest.get('discord_gateway_enabled',False):continue
                if role=='worker' and datetime.now(timezone.utc)<worker_after:continue
                child=children.get(role)
                if child is not None and child.poll() is None:continue
                if child is not None:log(state,role,'exited',child.returncode)
                if time.monotonic()-last_start.get(role,-60)<30:continue
                env=os.environ.copy();env.update({k:str(v) for k,v in config['worker' if role=='discord' else 'api' if role=='digital' else role].items()})
                env['AHSAN_DESKTOP_STATE']=str(state)
                if not env.get('WORKER_JOBS_NOT_BEFORE'):
                    raise ValueError('Historical queue exclusion boundary is required')
                if role=='worker' and env.get('WORKER_EXECUTION_MODE')!='normal':
                    raise ValueError('Explicit reviewed normal-mode configuration required')
                children[role]=subprocess.Popen(args,cwd=REPO/'Core',env=env,
                    stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW)
                last_start[role]=time.monotonic();log(state,role,'started')
            (state/'status.json').write_text(json.dumps({'controller_pid':os.getpid(),
                'at':datetime.now(timezone.utc).isoformat(),'services':{
                role:child.poll() is None for role,child in children.items()},
                'worker_effective_at':manifest['worker_effective_at']}),encoding='utf-8')
            time.sleep(2)
    finally:
        for role in ('digital','discord','worker','api'):
            child=children.get(role)
            if child is not None and child.poll() is None:
                child.terminate()
                try:child.wait(timeout=15)
                except subprocess.TimeoutExpired:child.kill();child.wait(timeout=10)
                log(state,role,'stopped')
        if pg_started:pg_control(manifest,state,'stop')
        (state/'status.json').write_text(json.dumps({'stopped':True}),encoding='utf-8')
        handle.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=['run','stop','status','backup'])
    parser.add_argument('--manifest',required=True,type=Path)
    args=parser.parse_args()
    try:
        if args.command=='stop':
            (args.manifest.parent/'stop.request').touch()
            print(json.dumps({'stop_requested':True}))
        elif args.command=='status':
            path=args.manifest.parent/'status.json'
            print(path.read_text(encoding='utf-8') if path.exists() else '{"installed":false}')
        else:
            manifest,state,config,key=load(args.manifest)
            if args.command=='backup':print(json.dumps(backup(manifest,state,config,key)))
            else:run(manifest,state,config)
    except Exception as exc:
        print(json.dumps({'ok':False,'category':type(exc).__name__}))
        raise SystemExit(1) from None
