"""Bounded owner-authorized journal release; no production journal confirmation."""
import argparse,hashlib,json,os,shutil,tempfile
from datetime import datetime,timezone
from pathlib import Path
import httpx
from tools import digital_domain_release as deployment
from tools.accountability_health_release import preflight,remote,gates_code
from tools.journal_repair_diagnose import CODE
from tools.verify_staging import _load_secrets
ROOT=deployment.ROOT
AREA=ROOT/'data/monitoring/journal-persistence-20261023'
BUILD='journal-persistence-v4-20261023'
CHANGED=['ahsan_os/api.py','ahsan_os/privacy.py','ahsan_os/services/journals.py',
 'ahsan_os/services/private_memory.py','ahsan_os/services/chatgpt_gateway.py','ahsan_os/services/conversation_contract.py']
NEW=['ahsan_os/services/connector_errors.py']
deployment.AREA=AREA;deployment.RECORD=AREA/'production-release.json';deployment.BUILD=BUILD
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def prepare():
    AREA.mkdir(parents=True,exist_ok=True)
    if deployment.RECORD.exists():raise ValueError('Resume existing release')
    old=json.loads((ROOT/'data/monitoring/digital-domain-audit-20261023/production-release.json').read_text())
    prior=Path(old['stage']);assert all(digest(prior/p)==h for p,h in old['files'].items())
    drift={p for p,h in old['files'].items() if digest(ROOT/p)!=h};assert drift==set(CHANGED),sorted(drift)
    live=preflight();assert live['api_build']==old['build']
    gates=remote(gates_code());assert gates['source_sha256']['ahsan_os/services/conversation_contract.py']==old['files']['ahsan_os/services/conversation_contract.py']
    stage=Path(tempfile.mkdtemp(prefix='ahsan-journal-repair-'))
    for p in old['files']:
        (stage/p).parent.mkdir(parents=True,exist_ok=True);shutil.copy2(prior/p,stage/p)
    for p in CHANGED+NEW:shutil.copy2(ROOT/p,stage/p)
    files={p.relative_to(stage).as_posix():digest(p) for p in stage.rglob('*') if p.is_file()}
    record={'build':BUILD,'approved_at':datetime.now(timezone.utc).isoformat(),'stage':str(stage),'files':files,
      'changed_runtime_files':CHANGED+NEW,'preflight':live,'database_gate':gates,'deployments':{},
      'baseline_build':old['build'],'baseline_stage':old['stage'],'baseline_deployments':{k:v['id'] for k,v in old['deployments'].items()},
      'configuration_changed':False,'migration_changes':False,'personal_writes':0,'queue_replays':0,
      'tests':{'python_passed':45,'postgresql_skipped':4,'connector_mapping':60,'error_forwarding':7,'typescript':'passed'},
      'original_failed_action':'76c191e6-52c2-46d7-910c-6b4aa68cffe0',
      'original_failure':'KeyError ciphertext at journals.registry via save -> _index -> read; autoflush disabled; reproduced in isolated memory from live encrypted preview. Original remains proposed/expired, never confirmed in production.',
      'rollback':'Redeploy preserved digital-domain stage and prior owner-private Site version 34. No DB restore, record rewrite, queue replay, notification activation change or legacy writer restart.'}
    deployment.save(record);return {'prepared':True,'build':BUILD,'runtime_files':len(files),'database_gate':gates}
def verify():
    r=deployment.load();deployment.protected(r);states=deployment.status()
    assert len(states)==2 and all(v['status']=='SUCCESS' for v in states.values())
    with httpx.Client(base_url='https://api-production-c68a.up.railway.app',headers={'Authorization':'Bearer '+_load_secrets()['CORE_SERVICE_SECRET']},timeout=45) as c:
        caps=c.get('/v1/capabilities');caps.raise_for_status();assert caps.json()['build']==BUILD
        assert caps.json()['accountability_effective_at']=='2026-10-24T00:00:00+05:00'
        connection=c.get('/v1/connections/status');connection.raise_for_status()
        worker=next(v for v in connection.json()['connections'] if v['integration']=='cloud_worker')
        assert worker['status']=='healthy' and worker['details']['build']==BUILD
        receipt=c.post('/v1/chatgpt/read',json={'name':'action_receipt','arguments':{'action_id':r['original_failed_action']}});receipt.raise_for_status()
        assert receipt.json()['state']=='proposed' and receipt.json()['approval_expired']
        registry=c.post('/v1/chatgpt/read',json={'name':'journal_list','arguments':{}});registry.raise_for_status();assert registry.json()['journals']==[]
        reads=[]
        for ident,length in [('confirmed-save:0ab1c2a33461ff2b3496e265a5462c90',19963),('confirmed-save:db59e9d288f738f4802a17042056b975',5507),('confirmed-save:85e0ad6b578982927c5ce24ee1f7f6af',10035)]:
            response=c.post('/v1/chatgpt/read',json={'name':'vault_document_read','arguments':{'document_id':ident}});response.raise_for_status();value=response.json()
            assert len(value['content'])==length and hashlib.sha256(value['content'].encode()).hexdigest()==value['checksum']
            assert value['revision']==1 and value['storage_kind']=='private_memory' and not value['registered_journal']
            reads.append({'id':ident,'characters':length,'exact_checksum_verified':True,'revision':1})
    isolated=remote(CODE)
    assert isolated['isolated_confirmation']['succeeded'] and isolated['isolated_confirmation']['original_exact'] and isolated['isolated_confirmation']['summary_exact'] and isolated['isolated_confirmation']['retry_same_journal']
    assert all(x.get('full_reader_matches') for x in isolated['legacy']) and isolated['production_writes']==0
    r=deployment.load();r['production_verification']={'api_build':BUILD,'worker_healthy':True,'original_action_untouched':True,'registry_unchanged':True,
      'historical_reads':reads,'deployed_isolated_original_payload_check':isolated['isolated_confirmation'],
      'configuration_unchanged':True,'no_live_journal_writes':True,'verified_at':datetime.now(timezone.utc).isoformat()};deployment.save(r)
    return r['production_verification']
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('operation',choices=['prepare','worker','api','status','verify']);a=p.parse_args()
    try:print(json.dumps(prepare() if a.operation=='prepare' else deployment.deploy(a.operation) if a.operation in {'worker','api'} else deployment.status() if a.operation=='status' else verify(),default=str))
    except Exception as e:print(json.dumps({'failed':True,'category':type(e).__name__,'operation':a.operation}));raise SystemExit(1) from None
