"""Sanitized owner-authorized resumption checks; optional one ready notification."""
import argparse,json
from datetime import datetime,timezone
from tools.resume_cloud_services import COMMON,execute,REPORT,FOLDER
from tools.cloud_restore_access import access

def main():
    p=argparse.ArgumentParser();p.add_argument('--notify',action='store_true');args=p.parse_args()
    report=json.loads(REPORT.read_text())
    identities=[j for b in json.loads((FOLDER/'recovery-proposal.json').read_text())['batches'] for j in b['job_ids']]
    code=COMMON+f'''
from collections import Counter
from ahsan_os.vault_models import CloudVault
from ahsan_os.services.delivery_receipts import delivery_receipt
from ahsan_os.services.worker_recovery import DATE_REPAIR_HOLDS,owned_scope
from ahsan_os.models import JobRun,ConnectionStatus
from ahsan_os.services.routine import routine_preferences
from ahsan_os.services.telegram_delivery import queue_private_reply
with SessionLocal() as s:
    jobs=list(s.scalars(select(ProjectionOutbox).where(owned_scope(settings))))
    selected=[j for j in jobs if j.job_id in {repr(identities)}]
    journal=delivery_receipt(s,settings,'203e56d6-61ac-4a80-a384-da74475b4bd0')
    for doc in journal['documents']:
        for device in doc['devices']:device.pop('label',None)
    v=s.scalar(select(CloudVault).where(CloudVault.user_id==settings.user_id))
    w=s.get(ConnectionStatus,'cloud_worker')
    routine=routine_preferences(s,settings)
    runs=list(s.scalars(select(JobRun).where(JobRun.job_name=='scheduled_occurrence',JobRun.detail['owner'].as_string()==settings.user_id).order_by(JobRun.started_at.desc()).limit(40)))
    notification=None
    if {args.notify!r}:
        if settings.worker_execution_mode!='normal' or len(selected)!=232 or any(j.status!='completed' for j in selected):raise ValueError('Readiness not verified')
        notification=queue_private_reply(s,settings,'services-ready-20261020','Ahsan OS cloud processing is back on. The 232 approved queued projections have finished, and your earlier journal has an online save receipt. Your usual 6:00 AM and 8:30 PM check-ins are enabled, subject to quiet hours and your pause/rest settings. Phone download is separate. Historical date repairs and two old blocked requests remain on hold.')
        s.commit()
    result={{'mode':settings.worker_execution_mode,'worker_status':w.status if w else None,'worker_last_success':w.last_success_at.isoformat() if w and w.last_success_at else None,'runtime':{{k:v for k,v in (w.details or {{}}).items() if k in ('build','execution_mode','queue_processing_enabled','maintenance_enabled','anomaly_outreach_enabled')}},
      'canonical':canonical_state(s),'original_jobs':dict(Counter(j.status for j in selected)),
      'nonterminal':dict(Counter(j.target+':'+j.status+':'+str(j.last_error) for j in jobs if j.status not in ('completed','cancelled'))),
      'excluded_date_jobs':dict(Counter(j.status for j in jobs if j.event_id in DATE_REPAIR_HOLDS)),
      'journal':journal,'vault_bytes':v.stored_bytes,'vault_limit':settings.cloud_vault_storage_limit_bytes,
      'routine':{{k:routine.get(k) for k in ('morning','evening','quiet_start','quiet_end')}},
      'scheduler':[{{'status':r.status,**{{k:r.detail.get(k) for k in ('kind','due_at','expires_at','decision','reason')}}}} for r in runs],
      'notification_job_id':notification.job_id if notification else None}}
    ready=[j for j in jobs if j.dedupe_key=='telegram:'+settings.user_id+':services-ready-20261020:reply']
    result['ready_notification']=[{{'state':j.status,'provider_receipts':len(j.payload.get('message_ids',[])),'error':j.last_error}} for j in ready]
    print(json.dumps(result))
'''
    with access() as identity:value=execute(identity,code,timeout=90)
    value['verified_at']=datetime.now(timezone.utc).isoformat()
    value['canonical_unchanged']=value['canonical']==report['before']['canonical']
    report['latest_verification']=value
    if value['mode']=='normal' and value['runtime'].get('queue_processing_enabled') and value['original_jobs']=={'completed':232}:
        report['normal_enabled']=True
    REPORT.write_text(json.dumps(report,indent=2))
    print(json.dumps(value))

if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(json.dumps({'verification_failed':True,'category':type(exc).__name__}));raise SystemExit(1) from None
