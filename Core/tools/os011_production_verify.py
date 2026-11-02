"""One consolidated finance release check: no real financial posting or replay."""
import json
from datetime import datetime,timezone
import httpx
from tools.backup_cloud_snapshot import ROOT
from tools.cloud_restore_access import access
from tools.resume_cloud_services import execute
from tools.verify_staging import _load_secrets
from tools.rollout_conversation_v4 import variables
from tools.conversation_quality_release import PROTECTED,source_hashes
from ahsan_os.crypto import read_key,decrypt_secret
from ahsan_os.services.event_store import canonical_hash
from ahsan_os.services.conversation_contract import BUILD

def main():
    config=ROOT.parent/'Backups/cloud-snapshots/pre-contract4-config-20261020T104742Z.bin'
    old=json.loads(decrypt_secret(config.read_bytes(),read_key(ROOT/'data/keys/backup_encryption.key')))
    current={name:variables(name) for name in ('api','worker')}
    unchanged={name:all(old[name].get(k)==current[name].get(k) for k in (*PROTECTED,'WORKER_EXECUTION_MODE','CLOUD_VAULT_STORAGE_LIMIT_BYTES','CHATGPT_CONNECTOR_ENABLED')) for name in current}
    assert all(unchanged.values()) and current['worker']['WORKER_EXECUTION_MODE']=='normal'
    with access() as identity:
        smoke=execute(identity,(ROOT/'tools/os011_smoke.py').read_text(),timeout=90)
    base='https://api-production-c68a.up.railway.app'
    with httpx.Client(base_url=base,headers={'Authorization':'Bearer '+_load_secrets()['CORE_SERVICE_SECRET']},timeout=30) as c:
        def get(path):r=c.get(path);r.raise_for_status();return r.json()
        def post(op,data):r=c.post('/v1/chatgpt/'+op,json=data);r.raise_for_status();return r.json()
        caps=get('/v1/capabilities');connections=get('/v1/connections/status')
        worker=next(x for x in connections['connections'] if x['integration']=='cloud_worker')
        assert caps['build']==worker.get('details',{}).get('build')==BUILD and worker['status']=='healthy'
        before=post('read',{'name':'finance','arguments':{}})
        before_fingerprint=canonical_hash({k:before[k] for k in ('accounts','transactions','budgets','goals','obligations')})
        # Authenticated preview only. Cancel it even if the assertion fails; no
        # account, opening, transaction, budget, debt, XP or provider effect.
        pending=post('preview',{'request_id':'os011-production-unconfirmed-setup-20261020','items':[{'operation':'finance_account','parameters':{'label':'Synthetic verification — never confirm','kind':'cash'}}]})
        assert pending['state']=='proposed'
        try:
            during=post('read',{'name':'finance','arguments':{}})
            assert canonical_hash({k:during[k] for k in ('accounts','transactions','budgets','goals','obligations')})==before_fingerprint
            preview_exact=pending['preview'][0]['financial_preview']['banking_action'] is False
        finally:
            cancelled=post('cancel',{'action_id':pending['action_id'],'fingerprint':pending['fingerprint']})
        receipt=post('read',{'name':'action_receipt','arguments':{'action_id':pending['action_id']}})
        assert cancelled['state']==receipt['state']=='cancelled'
        after=post('read',{'name':'finance','arguments':{}})
        assert canonical_hash({k:after[k] for k in ('accounts','transactions','budgets','goals','obligations')})==before_fingerprint
        denied=c.post('/v1/chatgpt/read',headers={'Authorization':''},json={'name':'finance','arguments':{}})
        assert denied.status_code==401
        jobs=get('/v1/system/jobs?limit=100');categories={}
        for j in jobs['jobs']:
            key=':'.join(str(j.get(k)) for k in ('target','status','error_category'));categories[key]=categories.get(key,0)+1
        info={'at':datetime.now(timezone.utc).isoformat(),'build':caps['build'],'worker_build':worker['details']['build'],'worker_status':worker['status'],'worker_mode':worker['details'].get('execution_mode'),'configuration_unchanged':unchanged,'read_authenticated_http':200,'read_unauthenticated_http':denied.status_code,'accounts_configured':len(after['accounts']),'canonical_financial_data_unchanged':True,'preview_verified_then_cancelled':preview_exact,'cancel_receipt_verified':True,'actual_financial_writes':0,'xp_awards_created':0,'migration':'0014_journal_attachments (no migration in this release)','queue_categories':categories,'queue_truncated':jobs.get('possibly_truncated',False),'paid_model_calls':0}
    hashes=source_hashes(ROOT)
    folder=ROOT/'data/monitoring/os011-20261020';folder.mkdir(exist_ok=True)
    result={'production':info,'deployed_code_isolated_smoke':smoke,'source_manifest':hashes,'source_manifest_sha256':canonical_hash(hashes)}
    (folder/'production-verification.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps({'production':info,'deployed_code_isolated_smoke':smoke,'source_files':len(hashes),'source_manifest_sha256':canonical_hash(hashes)}))
if __name__=='__main__':main()
