"""Read-only deployed checks and exact, UNAPPROVED recovery/repair proposals."""
from collections import Counter
from datetime import datetime,timezone
import base64
import hashlib
import json
from pathlib import Path
import httpx
from ahsan_os.crypto import decrypt_secret,read_key
from ahsan_os.settings import Settings
from ahsan_os.services.chatgpt_gateway import unpack
from tools.conversation_quality_release import PROTECTED
from tools.rollout_conversation_v4 import variables
from tools.backup_cloud_snapshot import ROOT


def main():
    before=json.loads(decrypt_secret((ROOT.parent/'Backups/cloud-snapshots/pre-contract4-config-20261019T152929Z.bin').read_bytes(),read_key(ROOT/'data/keys/backup_encryption.key')))
    config={n:variables(n) for n in ('api','worker')}
    unchanged={n:all(before[n].get(k)==config[n].get(k) for k in PROTECTED) for n in config}
    if not all(unchanged.values()):raise ValueError('Protected configuration changed')
    current=config['api']
    settings=Settings(_env_file=None,**{k.lower():v for k,v in current.items() if k.lower() in Settings.model_fields})
    folder=ROOT/'data/monitoring/live-decision-20261019'
    folder.mkdir(exist_ok=True)
    report={'at':datetime.now(timezone.utc).isoformat(),'protected_configuration_unchanged':unchanged,
        'model_calls_started':0,'personal_repairs_applied':False,'recovery_executed':False}
    with httpx.Client(base_url='https://api-production-c68a.up.railway.app',
        headers={'Authorization':'Bearer '+current['CORE_SERVICE_SECRET']},timeout=30) as client:
        health=client.get('/healthz');health.raise_for_status()
        caps=client.get('/v1/capabilities');caps.raise_for_status()
        forbidden=client.get('/v1/capabilities',headers={'Authorization':''})
        assert forbidden.status_code in (401,403)
        report.update(api_health=health.status_code,build=caps.json().get('build'),
            unauthenticated_status=forbidden.status_code)
        report['read_checks']=[]
        for name,args in [('diagnostics',{}),('personal_records',{'kind':'learning_book','limit':1}),
            ('personal_records',{'kind':'screen_time','limit':1}),('journal_list',{'limit':1})]:
            response=client.post('/v1/chatgpt/read',json={'name':name,'arguments':args})
            report['read_checks'].append({'tool':name,'kind':args.get('kind'),'status':response.status_code})
            response.raise_for_status()
            if name=='diagnostics':
                d=response.json();report['worker']=d.get('worker');report['queue']=d.get('queue')
                report['recorded_month_estimate_usd']=d.get('backend_month_recorded_estimate_usd')
        for path,key in [('/v1/time-policy','time_policy'),('/v1/scheduler/decisions','scheduler'),('/v1/observations','observations')]:
            response=client.get(path);report[key+'_status']=response.status_code
        telegram=client.get('/v1/system/telegram');telegram.raise_for_status()
        report['telegram']={k:telegram.json().get(k) for k in ('provider_reachable','webhook_matches','pending_update_count','queued_intake_enabled')}
        jobs=[];cursor=None;through=None
        for _ in range(20):
            response=client.get('/v1/system/jobs',params={'limit':100,**({'cursor':cursor} if cursor else {})})
            response.raise_for_status();page=response.json()
            if through and page['through']!=through:raise ValueError('Inventory watermark changed')
            through=page['through'];jobs.extend(page['jobs']);cursor=page.get('next_cursor')
            if not cursor:break
        if cursor:raise ValueError('Inventory exceeds bounded inspection')
        if len({j['job_id'] for j in jobs})!=len(jobs):raise ValueError('Duplicate inventory page')
        safe=sorted([j for j in jobs if j['recovery_disposition']=='safe_to_resume'],key=lambda j:j['job_id'])
        batches=[]
        for start in range(0,len(safe),25):
            selected=safe[start:start+25]
            response=client.get('/v1/system/recovery-manifest',params=[('job_id',j['job_id']) for j in selected])
            response.raise_for_status();packet=response.json()
            if packet.get('approved') is not False:raise ValueError('Unexpected approved manifest')
            identity=f'batch-{len(batches)+1:02d}.json'
            (folder/identity).write_text(json.dumps(packet,indent=2))
            batches.append({'file':identity,'fingerprint':packet['fingerprint'],'expires_at':packet['expires_at'],
                'jobs':len(selected),'effects':dict(Counter(j['target'] for j in selected)),
                'job_ids':[j['job_id'] for j in selected]})
        proposal={'build':report['build'],'through':through,'approved':False,'executed':False,
            'batches':batches,'excluded':[j for j in jobs if j['recovery_disposition']!='safe_to_resume'],
            'effects':'Resume existing projection identities only; no new activities, commitments or XP; reconcile external original receipts.',
            'normal_mode':'Not enabled. After separately approved recovery, recheck holds, uncertain deliveries and reminder occurrences; expire stale reminders without sending, then approve normal mode.'}
        proposal['bundle_fingerprint']=hashlib.sha256(json.dumps(batches,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        (folder/'recovery-proposal.json').write_text(json.dumps(proposal,indent=2))
        report['recovery_proposal']={'fingerprint':proposal['bundle_fingerprint'],'batches':len(batches),
            'jobs':len(safe),'excluded':len(proposal['excluded']),'inventory_count':len(jobs),'through':through}
        response=client.get('/v1/system/date-repair-manifest')
        report['date_repair_status']=response.status_code
        if response.status_code==200:
            prepared=response.json();(folder/'date-repair-encrypted.json').write_text(json.dumps(prepared,indent=2))
            plan=unpack(prepared['ciphertext'],settings)
            preview={'fingerprint':prepared['fingerprint'],'expires_at':plan['expires_at'],
                'approved':False,'applied':False,'new_events':0,'new_awards':0,
                'items':[{'event_id':e['id'],'from':e['old_date'],'to':e['new_date'],
                    'awards':[{'id':a['id'],'points':a['points'],'category':a['category']} for a in e['awards']]}
                    for e in plan['snapshot']['events']],
                'limits':'Existing award identities/amounts preserved; affected-day caps checked; occurrence instants and frozen reports unchanged; projection holds retained.'}
            (folder/'date-repair-preview.json').write_text(json.dumps(preview,indent=2))
            report['date_repair_proposal']={'fingerprint':preview['fingerprint'],**prepared['counts']}
    (ROOT/'data/monitoring/live-acceptance-20261019.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report))


if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(json.dumps({'acceptance_incomplete':True,'category':type(exc).__name__}));raise SystemExit(1) from None
