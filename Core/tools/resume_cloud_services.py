"""Owner-authorized existing recovery bundle and cloud processing resumption.

No personal date repairs, old intake replays, model experiments or permission changes.
"""
import argparse
import base64
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
from tools.backup_cloud_snapshot import ROOT,PROJECT,ENVIRONMENT
from tools.cloud_restore_access import access,remote
from tools.rollout_conversation_v4 import cli,variables

FOLDER=ROOT/'data/monitoring/live-decision-20261019'
BUNDLE='857cca2aafa8f54d1554042e1fbee5a044f7da045a65740bd419670488bf57c4'
REPORT=ROOT/'data/monitoring/services-resumption-20261019.json'


def execute(identity,code,timeout=60):
    payload=base64.b64encode(code.encode()).decode()
    result=remote(identity,'worker',"/bin/sh -c 'cd /app && echo "+payload+" | base64 -d | python'",timeout=timeout)
    values=[]
    for line in result.stdout.splitlines():
        try:values.append(json.loads(line))
        except (ValueError,UnicodeDecodeError):pass
    if result.returncode or not values:
        import re
        errors=re.findall(rb'\b(?:ModuleNotFoundError|AttributeError|OperationalError|ImportError|SyntaxError|PermissionError|NameError|TypeError)\b',result.stderr)
        print(json.dumps({'remote_exit':result.returncode,'json_receipts':len(values),
            'categories':[e.decode() for e in errors],
            'shell_not_found':b'not found' in result.stderr,
            'no_such_file':b'No such file' in result.stderr,
            'remote_stderr_bytes':len(result.stderr)}),flush=True)
        raise RuntimeError('Remote operator failed; private output withheld')
    return values[-1]


COMMON='''
import json,base64,hashlib
from sqlalchemy import select,func
from ahsan_os.database import SessionLocal
from ahsan_os.settings import get_settings
from ahsan_os.models import Event,Commitment,XPLedger,ProjectionOutbox,CoachAction
from ahsan_os.services.event_store import canonical_hash
settings=get_settings()
def canonical_state(session):
    events=list(session.scalars(select(Event).where(Event.user_id==settings.user_id).order_by(Event.event_id)))
    awards=list(session.scalars(select(XPLedger).join(Event,Event.event_id==XPLedger.event_id).where(Event.user_id==settings.user_id).order_by(XPLedger.xp_id)))
    commitments=list(session.scalars(select(Commitment).join(Event,Event.event_id==Commitment.event_id).where(Event.user_id==settings.user_id).order_by(Commitment.commitment_id)))
    return {'events':len(events),'commitments':len(commitments),'awards':len(awards),
        'event_dates':canonical_hash([(e.event_id,str(e.operational_date)) for e in events]),
        'xp':canonical_hash([(a.xp_id,a.event_id,str(a.points),str(a.operational_date)) for a in awards]),
        'commitment_state':canonical_hash([(c.commitment_id,c.status,c.revision) for c in commitments])}
'''


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('operation',choices=['inspect','recover','normal','hold-storage','quota','refresh-recovery'])
    args=parser.parse_args()
    proposal=json.loads((FOLDER/'recovery-proposal.json').read_text())
    digest=hashlib.sha256(json.dumps(proposal['batches'],sort_keys=True,separators=(',',':')).encode()).hexdigest()
    if digest!=BUNDLE or proposal['bundle_fingerprint']!=BUNDLE:raise ValueError('Recovery scope changed')
    report=json.loads(REPORT.read_text()) if REPORT.exists() else {'bundle':BUNDLE,'batches':[],'normal_enabled':False}
    if args.operation=='quota':
        for service in ('api','worker'):
            cli('variable','set','CLOUD_VAULT_STORAGE_LIMIT_BYTES','--stdin','--skip-deploys','--json',
                '--project',PROJECT,'--environment',ENVIRONMENT,'--service',service,input=str(250*1024*1024))
            cli('deployment','redeploy','--project',PROJECT,'--environment',ENVIRONMENT,'--service',service,'--yes','--json')
        report['quota_approved_bytes']=250*1024*1024
        REPORT.write_text(json.dumps(report,indent=2));print(json.dumps({'approved_quota_bytes':250*1024*1024,'api_and_observation_worker_redeploy_requested':True}));return
    if args.operation=='normal':
        if not report.get('recovery_review_complete'):raise ValueError('Review bounded recovery outcomes first')
        values={'WORKER_EXECUTION_MODE':'normal','WORKER_RECOVERY_ACTION_ID':'','WORKER_RECOVERY_FINGERPRINT':''}
        for name,value in values.items():
            if variables('worker').get(name,'')!=value:
                cli('variable','set',name,'--stdin','--skip-deploys','--json',
                    '--project',PROJECT,'--environment',ENVIRONMENT,'--service','worker',input=value)
        response=json.loads(cli('deployment','redeploy','--project',PROJECT,'--environment',ENVIRONMENT,'--service','worker','--yes','--json'))
        report.update(normal_configuration_staged=True,normal_deployment_requested=True,
            normal_requested_at=datetime.now(timezone.utc).isoformat())
        REPORT.write_text(json.dumps(report,indent=2));print(json.dumps({'normal_configuration_staged':True,'redeploy_requested':True}));return
    if variables('worker').get('WORKER_EXECUTION_MODE')!='observe':raise ValueError('Observation worker required for isolated batch execution')
    with access() as identity:
        if args.operation=='refresh-recovery':
            allowed=[j for b in proposal['batches'] for j in b['job_ids']]
            failed=[f['job_id'] for b in report['batches'] for f in b.get('failures',[]) if f['category']=='vault_storage_limit_uploads_paused']
            code=COMMON+f'''
from ahsan_os.services.owner_lock import lock_owner
from ahsan_os.services.worker_recovery import owned_scope
from ahsan_os.models import utc_now
from ahsan_os.vault_models import CloudVault
from datetime import timedelta
from ahsan_os.operational_time import ensure_aware
failed={repr(failed)}
with SessionLocal() as s:
    lock_owner(s,settings.user_id)
    if settings.cloud_vault_storage_limit_bytes!=262144000:raise ValueError('Approved storage limit is not active')
    rows=list(s.scalars(select(ProjectionOutbox).where(owned_scope(settings),ProjectionOutbox.job_id.in_(failed)).with_for_update()))
    if len(rows)!=len(failed) or any((j.locked_at and ensure_aware(j.locked_at)>ensure_aware(utc_now())-timedelta(minutes=10)) or j.target!='obsidian' or j.last_error!='vault_storage_limit_uploads_paused' or j.status not in ('pending','blocked') for j in rows):raise ValueError('Failed job changed or lease still fresh; no retry')
    for j in rows:
        j.status='pending';j.last_error=None;j.available_at=utc_now();j.locked_at=None
    s.commit()
    vault=s.scalar(select(CloudVault).where(CloudVault.user_id==settings.user_id))
    print(json.dumps({{'retry_job_ids':[j.job_id for j in rows],'vault_bytes':vault.stored_bytes,'vault_limit':settings.cloud_vault_storage_limit_bytes,'canonical':canonical_state(s)}}))
'''
            value=execute(identity,code)
            if value['canonical']!=report['before']['canonical']:raise ValueError('Canonical baseline changed; inspect')
            import httpx
            current=variables('api')
            with httpx.Client(base_url='https://api-production-c68a.up.railway.app',headers={'Authorization':'Bearer '+current['CORE_SERVICE_SECRET']},timeout=30) as client:
                jobs=[];cursor=None
                for _ in range(20):
                    response=client.get('/v1/system/jobs',params={'limit':100,**({'cursor':cursor} if cursor else {})});response.raise_for_status();page=response.json();jobs.extend(page['jobs']);cursor=page.get('next_cursor')
                    if not cursor:break
                if cursor:raise ValueError('Inventory truncated')
                selected=sorted([j for j in jobs if j['job_id'] in allowed and j['recovery_disposition']=='safe_to_resume'],key=lambda j:j['job_id'])
                batches=[]
                for start in range(0,len(selected),25):
                    group=selected[start:start+25]
                    response=client.get('/v1/system/recovery-manifest',params=[('job_id',j['job_id']) for j in group]);response.raise_for_status();packet=response.json()
                    filename=f'after-quota-{len(batches)+1:02d}.json';(FOLDER/filename).write_text(json.dumps(packet,indent=2))
                    batches.append({'file':filename,'fingerprint':packet['fingerprint'],'job_ids':[j['job_id'] for j in group]})
            report['remaining_nonvault_batches']=batches
            report['quota_retry']=value
            REPORT.write_text(json.dumps(report,indent=2));print(json.dumps({'retry':value,'remaining_original_jobs':len(selected),'batches':len(batches)}));return
        if args.operation=='hold-storage':
            allowed=[j for b in proposal['batches'] for j in b['job_ids']]
            code=COMMON+f'''
from ahsan_os.services.owner_lock import lock_owner
from ahsan_os.services.conversation_history import encrypt_history
from ahsan_os.models import utc_now
from ahsan_os.vault_models import CloudVault
allowed={repr(allowed)}
with SessionLocal() as s:
    lock_owner(s,settings.user_id)
    vault=s.scalar(select(CloudVault).where(CloudVault.user_id==settings.user_id))
    if not vault or vault.stored_bytes<settings.cloud_vault_storage_limit_bytes-3000000:raise ValueError('Fresh storage-limit evidence required')
    rows=list(s.scalars(select(ProjectionOutbox).where(ProjectionOutbox.job_id.in_(allowed),ProjectionOutbox.target=='obsidian',ProjectionOutbox.status=='pending').with_for_update()))
    if any(j.locked_at for j in rows):raise ValueError('Projection in flight')
    before=[{{'id':j.job_id,'status':j.status,'error':j.last_error,'available_at':j.available_at.isoformat()}} for j in rows]
    for j in rows:
        j.status='blocked';j.last_error='vault_storage_limit_uploads_paused';j.locked_at=None
    action=CoachAction(user_id=settings.user_id,action_type='storage_recovery_hold',status='completed',
        idempotency_key='storage-hold-20261019:'+canonical_hash(before),confirmed_at=utc_now(),
        proposal={{'ciphertext':base64.b64encode(encrypt_history(json.dumps(before).encode(),settings)).decode(),'count':len(rows),'reason':'preserve originals; existing vault quota; no deletion or quota increase'}})
    s.add(action);s.commit()
    print(json.dumps({{'held':len(rows),'hold_action_id':action.action_id,'vault_bytes':vault.stored_bytes,'vault_limit':settings.cloud_vault_storage_limit_bytes,'canonical':canonical_state(s)}}))
'''
            value=execute(identity,code)
            if value['canonical']!=report['before']['canonical']:raise ValueError('Canonical baseline changed; inspect')
            report['storage_hold']=value
            # Re-inspect only the same previously approved identities. A partial
            # failure is never replayed or disguised as a completed old batch.
            import httpx
            current=variables('api')
            with httpx.Client(base_url='https://api-production-c68a.up.railway.app',headers={'Authorization':'Bearer '+current['CORE_SERVICE_SECRET']},timeout=30) as client:
                jobs=[];cursor=None
                for _ in range(20):
                    response=client.get('/v1/system/jobs',params={'limit':100,**({'cursor':cursor} if cursor else {})});response.raise_for_status()
                    page=response.json();jobs.extend(page['jobs']);cursor=page.get('next_cursor')
                    if not cursor:break
                if cursor:raise ValueError('Inventory truncated')
                selected=sorted([j for j in jobs if j['job_id'] in allowed and j['recovery_disposition']=='safe_to_resume' and j['target']!='obsidian'],key=lambda j:j['job_id'])
                batches=[]
                for start in range(0,len(selected),25):
                    group=selected[start:start+25]
                    response=client.get('/v1/system/recovery-manifest',params=[('job_id',j['job_id']) for j in group]);response.raise_for_status();packet=response.json()
                    filename=f'remaining-nonvault-{len(batches)+1:02d}.json'
                    (FOLDER/filename).write_text(json.dumps(packet,indent=2))
                    batches.append({'file':filename,'fingerprint':packet['fingerprint'],'job_ids':[j['job_id'] for j in group]})
            report['remaining_nonvault_batches']=batches
            REPORT.write_text(json.dumps(report,indent=2));print(json.dumps({'storage_hold':value,'remaining_nonvault_jobs':len(selected),'batches':len(batches)}));return
        if args.operation=='inspect':
            code=COMMON+'''
from ahsan_os.vault_models import CloudVault
with SessionLocal() as s:
    v=s.scalar(select(CloudVault).where(CloudVault.user_id==settings.user_id))
    print(json.dumps({'canonical':canonical_state(s),'vault_bytes':v.stored_bytes if v else None,'vault_limit':settings.cloud_vault_storage_limit_bytes,'mode':settings.worker_execution_mode}))
'''
            value=execute(identity,code);report['before']=value
            REPORT.write_text(json.dumps(report,indent=2));print(json.dumps(value));return
        if not report.get('before'):raise ValueError('Capture canonical baseline first')
        active_batches=report.get('remaining_nonvault_batches',proposal['batches'])
        for batch in active_batches:
            if any(v['file']==batch['file'] and v.get('state')=='completed' for v in report['batches']):continue
            packet=json.loads((FOLDER/batch['file']).read_text())
            if packet['fingerprint']!=batch['fingerprint']:raise ValueError('Batch fingerprint changed')
            code=COMMON+f'''
from ahsan_os.services.worker_recovery import approve,authorized
from ahsan_os.worker import process_one_job
packet={repr(packet['encrypted_packet'])}
fingerprint={repr(batch['fingerprint'])}
with SessionLocal() as s:
    action=approve(s,settings,base64.b64decode(packet),fingerprint)
    s.commit();action_id=action.action_id
settings.worker_execution_mode='recover'
settings.worker_recovery_action_id=action_id
settings.worker_recovery_fingerprint=fingerprint
for _ in range(26):
    with SessionLocal() as s:
        action=s.get(CoachAction,action_id)
        if action.status in ('completed','blocked'):break
    process_one_job()
with SessionLocal() as s:
    action=s.get(CoachAction,action_id)
    result={{'state':action.status,'action_id':action_id,'progress':dict(__import__('collections').Counter(action.proposal.get('progress',{{}}).values())),'canonical':canonical_state(s)}}
    if action.status=='blocked':
        failed=[k for k,v in action.proposal.get('progress',{{}}).items() if v=='failed']
        result['failures']=[{{'job_id':j.job_id,'target':j.target,'status':j.status,'category':j.last_error}} for j in s.scalars(select(ProjectionOutbox).where(ProjectionOutbox.job_id.in_(failed)))]
    print(json.dumps(result))
'''
            value=execute(identity,code,timeout=240)
            record={'file':batch['file'],'fingerprint':batch['fingerprint'],**value,'at':datetime.now(timezone.utc).isoformat()}
            report['batches']=[r for r in report['batches'] if r['file']!=batch['file']]+[record]
            REPORT.write_text(json.dumps(report,indent=2))
            print(json.dumps(record),flush=True)
            if value['canonical']!=report['before']['canonical']:raise ValueError('Canonical records changed during projection recovery; review before proceeding')
            if value['state']!='completed':raise ValueError('Recovery batch stopped; inspect retained failure')
        report['recovery_review_complete']=True
        REPORT.write_text(json.dumps(report,indent=2))


if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(json.dumps({'resumption_incomplete':True,'category':type(exc).__name__}));raise SystemExit(1) from None
