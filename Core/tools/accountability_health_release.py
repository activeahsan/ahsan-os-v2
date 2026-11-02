"""Bounded owner-requested health fix and seven transport-only smoke messages.

Never changes notification settings or personal canonical records. Original release
manifest/stage stay immutable. No retries of uncertain Telegram deliveries.
"""
import argparse,base64,hashlib,json,os,shutil,subprocess,tempfile
from datetime import datetime,timezone
from pathlib import Path
from tools.backup_cloud_snapshot import ROOT,PROJECT,ENVIRONMENT
from tools.rollout_conversation_v4 import cli,variables

BUILD='accountability-health-v4-20261023'
AREA=ROOT/'data/monitoring/accountability-health-20261023'
RECORD=AREA/'release.json'
EFFECTIVE='2026-10-24T00:00:00+05:00'
RUN='owner-notification-smoke-20261023-v1'
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def preflight():
    import httpx
    from tools.verify_staging import _load_secrets
    protected={}
    for name in ('worker','api'):
        v=variables(name)
        assert v['ACCOUNTABILITY_NOTIFICATIONS_ENABLED']=='true'
        assert datetime.fromisoformat(v['ACCOUNTABILITY_EFFECTIVE_AT'])==datetime.fromisoformat(EFFECTIVE)
        assert v['OPENAI_MODEL']=='gpt-6-luna' and v['OPENAI_MONTHLY_HARD_CEILING_USD']=='5'
        protected[name]=hashlib.sha256(json.dumps(v,sort_keys=True).encode()).hexdigest()
    with httpx.Client(base_url='https://api-production-c68a.up.railway.app',headers={'Authorization':'Bearer '+_load_secrets()['CORE_SERVICE_SECRET']},timeout=25) as c:
        caps=c.get('/v1/capabilities');caps.raise_for_status()
        assert caps.json()['contract_version']==4
        status=c.get('/v1/connections/status');status.raise_for_status()
        safe=[{'integration':x['integration'],'status':x['status'],'details':x.get('details',{})} for x in status.json()['connections'] if x['integration'] in {'cloud_worker','cloud_backup'}]
    return {'protected_configuration_sha256':protected,'api_build':caps.json()['build'],
        'effective_at':caps.json()['accountability_effective_at'],'connections':safe}

def prepare():
    original=ROOT/'data/monitoring/accountability-20261022/release.json'
    assert digest(original)=='eacf437dbab16f15d165378333d72f812163925f32d4f2965caa298affd04dc3'
    original_stage=json.loads((original.parent/'staged-runtime.json').read_text())
    previous=Path(original_stage['stage'])
    assert all(digest(previous/p)==h for p,h in original_stage['files'].items())
    stage=Path(tempfile.mkdtemp(prefix='ahsan-accountability-health-'))
    for p in original_stage['files']:
        (stage/p).parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(previous/p,stage/p)
    changed=['ahsan_os/services/accountability.py','ahsan_os/services/conversation_contract.py']
    for p in changed:shutil.copy2(ROOT/p,stage/p)
    files={p.relative_to(stage).as_posix():digest(p) for p in stage.rglob('*') if p.is_file()}
    assert {p for p,h in files.items() if original_stage['files'].get(p)!=h}==set(changed)
    return {'build':BUILD,'stage':str(stage),'files':files,'original_release_sha256':digest(original),
        'changed_runtime_files':changed,'guide_sha256':digest(ROOT/'docs/assistant-operating-guide.md'),
        'tests':'29 passed, 2 isolated PostgreSQL checks skipped; deployed-service smoke pending',
        'effective_at_unchanged':EFFECTIVE,'preflight':preflight()}

def deploy(service):
    r=json.loads(RECORD.read_text());stage=Path(r['stage'])
    assert all(digest(stage/p)==h for p,h in r['files'].items())
    preflight()
    if service=='api':
        current=json.loads(cli('deployment','list','--project',PROJECT,'--environment',ENVIRONMENT,'--service','worker','--limit','1','--json'))
        assert current[0]['id']==r['deployments']['worker'] and current[0]['status']=='SUCCESS'
    result=subprocess.run([os.environ['AHSAN_RAILWAY_BIN'],'up',str(stage),'--path-as-root',
        '--project',PROJECT,'--environment',ENVIRONMENT,'--service',service,'--detach','--json','--message',BUILD],capture_output=True,text=True,timeout=120)
    if result.returncode:raise RuntimeError('Deployment submission failed; provider output withheld')
    rows=json.loads(cli('deployment','list','--project',PROJECT,'--environment',ENVIRONMENT,'--service',service,'--limit','1','--json'))
    return {'service':service,'deployment':rows[0]['id'],'status':rows[0]['status']}

def remote(code):
    identity=Path.home()/'.ssh/id_ed25519_ahsan_release_5a5862702cf4454abec947da12c11ce7'
    public=identity.with_suffix('.pub');assert identity.is_file() and public.is_file()
    fingerprint=subprocess.run(['ssh-keygen','-lf',str(public)],capture_output=True,text=True,check=True).stdout.split()[1]
    try:
        cli('ssh','keys','add','--key',str(public),'--name','Ahsan bounded notification smoke',input='y\n')
        command="python -c 'import base64;exec(base64.b64decode(\""+base64.b64encode(code.encode()).decode()+"\"))'"
        result=subprocess.run([os.environ['AHSAN_RAILWAY_BIN'],'ssh','--project',PROJECT,'--environment',ENVIRONMENT,
            '--service','api','--identity-file',str(identity),command],cwd=ROOT,capture_output=True,text=True,timeout=90)
        if result.returncode:raise RuntimeError('Remote smoke failed; private output withheld')
        lines=[line.removeprefix('AHSAN_SAFE:') for line in result.stdout.splitlines() if line.startswith('AHSAN_SAFE:')]
        if not lines:raise RuntimeError('No bounded result returned')
        return json.loads(lines[-1])
    finally:
        if fingerprint in cli('ssh','keys','list'):cli('ssh','keys','remove',fingerprint,input='y\n')
        assert fingerprint not in cli('ssh','keys','list'),'Remote key removal not verified'
        # Existing locally retained key is not deleted or altered by this task.

def smoke_code():
    return '''
import json
from datetime import datetime,timedelta
from types import SimpleNamespace
from sqlalchemy import create_engine,select
from sqlalchemy.orm import Session
from ahsan_os.settings import get_settings
from ahsan_os.database import Base,SessionLocal
from ahsan_os import models,vault_models
from ahsan_os.services import accountability as a
from ahsan_os.services.telegram_delivery import queue_private_reply
from ahsan_os.services.conversation_contract import BUILD
s=get_settings();assert BUILD=="accountability-health-v4-20261023"
assert s.telegram_allowed_user_id and s.accountability_effective_at==datetime.fromisoformat("2026-10-24T00:00:00+05:00")
now=datetime.now(a.ZONE);day=now.date();memory=create_engine('sqlite+pysqlite:///:memory:')
Base.metadata.create_all(memory)
texts=[]
with Session(memory) as db:
 for kind in ('morning','evening','journal','finance'):
  r=a.root(db,s,kind,day,'synthetic-smoke-only',now+timedelta(hours=1),0)
  text=a.prompt(db,s,r,now)
  texts.append((kind,text))
 for kind in ('weekly','monthly','annual'):
  report=models.ReportPeriod(user_id=s.user_id,period_type=kind,period_start=day-timedelta(days=7),period_end=day-timedelta(days=1),operational_timezone='Asia/Karachi',state='published_quantitative')
  db.add(report);db.flush()
  revision=models.ReportRevision(report_id=report.report_id,revision_number=1,revision_type='quantitative',input_hash='0'*64,change_summary='Synthetic transport example only',local_context_status='missing',model_version='none',scoring_version='synthetic',published_at=now)
  db.add(revision);db.flush()
  r=a.root(db,s,'report',day,report.report_id,now+timedelta(hours=1),0)
  r.detail={**r.detail,'report_revision':revision.revision_id}
  texts.append((kind,a.prompt(db,s,r,now)))
with SessionLocal() as db:
 ids=[]
 for kind,text in texts:
  label='TEST ONLY — '+kind.upper()+' notification transport check. Example, not an actual due reminder or published report. No action is required; replying does not complete your real check-in. Normal schedules are unchanged.\\n\\n'
  job=queue_private_reply(db,s,"owner-notification-smoke-20261023-v1:"+kind,label+text)
  ids.append({'kind':kind,'job_id':job.job_id,'state':job.status})
 db.commit()
 print('AHSAN_SAFE:'+json.dumps({'build':BUILD,'smoke_jobs':ids,'settings_changed':False,'canonical_personal_writes':0,'note':'Synthetic prompt examples through real encrypted outbox; no synthetic published report or finance records in production.'}))
memory.dispose()
'''

def receipts_code():
    return '''
import json
from datetime import datetime
from sqlalchemy import select
from ahsan_os.database import SessionLocal
from ahsan_os.settings import get_settings
from ahsan_os.models import ProjectionOutbox
s=get_settings()
with SessionLocal() as db:
 rows=list(db.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id==s.user_id,ProjectionOutbox.dedupe_key.like('telegram:'+s.user_id+':owner-notification-smoke-20261023-v1:%'))))
 print('AHSAN_SAFE:'+json.dumps({'jobs':[{'id':r.job_id,'kind':r.dedupe_key.split(':')[-2],'state':r.status,'attempts':r.attempts,'message_ids':r.payload.get('message_ids',[]),'completed_at':str(r.completed_at) if r.completed_at else None} for r in rows],'settings_unchanged':s.accountability_notifications_enabled and s.accountability_effective_at==datetime.fromisoformat('2026-10-24T00:00:00+05:00')}))
'''

def gates_code():
    return '''
import json,hashlib
from pathlib import Path
from sqlalchemy import select,text
from ahsan_os.database import SessionLocal
from ahsan_os.models import ProjectionOutbox
from ahsan_os.vault_models import CloudBackupRun
with SessionLocal() as db:
 db.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
 db.execute(text("SET LOCAL statement_timeout='15s'"))
 backup=db.scalar(select(CloudBackupRun).order_by(CloudBackupRun.backup_date.desc()).limit(1))
 assert backup and backup.backup_date=='2026-10-23' and backup.status=='verified_uploaded' and backup.verified_tables==42
 heads=list(db.scalars(text('SELECT version_num FROM alembic_version')));assert heads==['0014_journal_attachments']
 states=[]
 for identity in ('7d693a05-43c9-4b28-a1cf-ec702c76c51e','db68033d-3043-4741-b968-4cebcdbdee44'):
  row=db.get(ProjectionOutbox,identity);assert row and row.status=='blocked' and row.attempts==5
  states.append({'id':identity,'state':row.status,'attempts':row.attempts})
 print('AHSAN_SAFE:'+json.dumps({'backup':{'status':backup.status,'date':backup.backup_date,'verified_tables':backup.verified_tables,'checksum':backup.checksum},'migration_heads':heads,'blocked_intakes':states,'source_sha256':{p:hashlib.sha256(Path('/app',p).read_bytes()).hexdigest() for p in ('ahsan_os/services/accountability.py','ahsan_os/services/conversation_contract.py')},'read_only_repeatable_read':True}))
'''

def isolated_code():
    source=base64.b64encode((ROOT/'tools/accountability_release_smoke.py').read_bytes()).decode()
    return "import base64,json\nns={'__name__':'isolated_release_smoke'}\nexec(base64.b64decode('"+source+"'),ns)\nprint('AHSAN_SAFE:'+json.dumps(ns['run']()))"

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('operation',choices=['prepare','worker','api','smoke','receipts','preflight','gates','isolated']);args=p.parse_args()
    try:
        result=prepare() if args.operation=='prepare' else deploy(args.operation) if args.operation in {'worker','api'} else remote({'smoke':smoke_code,'receipts':receipts_code,'gates':gates_code,'isolated':isolated_code}[args.operation]()) if args.operation in {'smoke','receipts','gates','isolated'} else preflight()
        print(json.dumps(result,default=str))
    except Exception as exc:
        print(json.dumps({'failed':True,'category':type(exc).__name__}));raise SystemExit(1) from None
