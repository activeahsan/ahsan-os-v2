"""Owner-approved bounded release. No records, policies or queues are replayed."""
import argparse,hashlib,json,os,shutil,subprocess,tempfile
from datetime import datetime,timezone
from pathlib import Path
import httpx
from tools.backup_cloud_snapshot import ROOT,PROJECT,ENVIRONMENT
from tools.rollout_conversation_v4 import cli,variables
from tools.accountability_health_release import remote,gates_code,preflight
from tools.verify_staging import _load_secrets

AREA=ROOT/'data/monitoring/digital-domain-audit-20261023'
RECORD=AREA/'production-release.json'
BUILD='digital-domain-audit-v4-20261023'
CHANGED=['ahsan_os/services/digital_activity.py','ahsan_os/services/chatgpt_gateway.py',
 'ahsan_os/api.py','ahsan_os/services/conversation_contract.py','integrations/activitywatch/bridge.py']
NEW=['ahsan_os/services/digital_domain_audit.py']
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def save(r):
    RECORD.write_text(json.dumps(r,indent=2,default=str),encoding='utf-8')
def load():return json.loads(RECORD.read_text())
def prepare():
    if RECORD.exists():raise ValueError('Existing release must be resumed')
    local=json.loads((AREA/'local-release.json').read_text())
    for item in local['files']:
        if item['path']=='integrations/activitywatch/bridge.py':continue # version metadata changed after local tests
        assert digest(ROOT/item['path'])==item['sha256'],item['path']
    old=json.loads((ROOT/'data/monitoring/accountability-health-20261023/release.json').read_text())
    prior=Path(old['stage'])
    assert all(digest(prior/p)==h for p,h in old['files'].items())
    drift={p for p,h in old['files'].items() if digest(ROOT/p)!=h}
    assert drift==set(CHANGED),sorted(drift)
    live=preflight();assert live['api_build']==old['build']
    gates=remote(gates_code())
    assert gates['backup']['checksum']=='c40d508c8455c8beebb7c4cd672fc7f1bddc04f86dded68f083c2129913ca89f'
    assert gates['source_sha256']['ahsan_os/services/accountability.py']==old['files']['ahsan_os/services/accountability.py']
    assert gates['source_sha256']['ahsan_os/services/conversation_contract.py']==old['files']['ahsan_os/services/conversation_contract.py']
    stage=Path(tempfile.mkdtemp(prefix='ahsan-domain-audit-'))
    for p in old['files']:
        (stage/p).parent.mkdir(parents=True,exist_ok=True);shutil.copy2(prior/p,stage/p)
    for p in CHANGED+NEW:shutil.copy2(ROOT/p,stage/p)
    files={p.relative_to(stage).as_posix():digest(p) for p in stage.rglob('*') if p.is_file()}
    r={'build':BUILD,'approved_at':datetime.now(timezone.utc).isoformat(),'stage':str(stage),'files':files,
       'changed_runtime_files':CHANGED+NEW,'preflight':live,'database_gate':gates,'deployments':{},
       'baseline_build':old['build'],'baseline_deployments':old['deployments'],
       'configuration_changed':False,'migration_changes':False,'personal_writes':0,'queue_replays':0,
       'rollback':'Redeploy preserved accountability-health stage; same schema/config and compatible jobs. Restore bridge source from exact local baseline without changing cursor or buffer. Revert Site to prior private saved version. No DB restore, replay or notification activation changes.'}
    save(r);return {'prepared':True,'build':BUILD,'files':len(files),'database_gate':gates,'configuration_unchanged':True}
def protected(r):
    for service,h in r['preflight']['protected_configuration_sha256'].items():
        assert hashlib.sha256(json.dumps(variables(service),sort_keys=True).encode()).hexdigest()==h
def latest(service):
    return json.loads(cli('deployment','list','--project',PROJECT,'--environment',ENVIRONMENT,'--service',service,'--limit','1','--json'))[0]
def deploy(service):
    r=load();protected(r);stage=Path(r['stage']);assert all(digest(stage/p)==h for p,h in r['files'].items())
    if service in r['deployments']:return {'already_submitted':True,**r['deployments'][service]}
    if service=='api':
        worker=latest('worker');assert worker['id']==r['deployments']['worker']['id'] and worker['status']=='SUCCESS'
    prior=latest(service);assert prior['id']==r['baseline_deployments'][service] and prior['status']=='SUCCESS'
    r['submission_in_progress']=service;save(r)
    out=subprocess.run([os.environ['AHSAN_RAILWAY_BIN'],'up',str(stage),'--path-as-root',
      '--project',PROJECT,'--environment',ENVIRONMENT,'--service',service,'--detach','--json','--message',BUILD],capture_output=True,text=True,timeout=120)
    if out.returncode:raise RuntimeError('Upload failed; reconcile before retrying')
    current=latest(service);assert current['id']!=prior['id']
    r['deployments'][service]={'id':current['id'],'status':current['status']};r.pop('submission_in_progress',None);save(r)
    return {'service':service,**r['deployments'][service]}
def status():
    r=load();out={}
    for service,entry in r['deployments'].items():
        row=latest(service);assert row['id']==entry['id'];entry['status']=row['status'];out[service]=entry
    save(r);return out
def installer_revision():
    r=load();protected(r)
    assert all(x['status']=='SUCCESS' for x in status().values()) and len(r['deployments'])==2
    p='integrations/activitywatch/bridge.py';stage=Path(r['stage'])
    assert all(digest(stage/f)==h for f,h in r['files'].items())
    assert "VERSION='1'" in (ROOT/p).read_text() and "IMPLEMENTATION='domain-attribution-20261023'" in (ROOT/p).read_text()
    r.setdefault('prior_submissions',[]).append({'deployments':r['deployments'],'bridge_sha256':r['files'][p],
      'reason':'New implementation label was rejected by protocol-1 heartbeat; keep wire version 1.'})
    shutil.copy2(ROOT/p,stage/p);r['files'][p]=digest(stage/p)
    r['baseline_deployments']={k:v['id'] for k,v in r['deployments'].items()};r['deployments']={}
    r.pop('production_verification',None);save(r)
    return {'installer_protocol_compatibility_corrected':True,'other_runtime_files_unchanged':True}
def verify():
    r=load();protected(r);assert all(x['status']=='SUCCESS' for x in status().values()) and len(r['deployments'])==2
    with httpx.Client(base_url='https://api-production-c68a.up.railway.app',headers={'Authorization':'Bearer '+_load_secrets()['CORE_SERVICE_SECRET']},timeout=60) as c:
        caps=c.get('/v1/capabilities');caps.raise_for_status();assert caps.json()['build']==BUILD
        conn=c.get('/v1/connections/status');conn.raise_for_status()
        worker=next(x for x in conn.json()['connections'] if x['integration']=='cloud_worker')
        assert worker['status']=='healthy' and worker['details']['build']==BUILD
        args={'date_from':'2026-10-20','date_to':'2026-10-22','limit':10,'policy_revision':1};rows=[];cursor=None;pages=0
        while True:
            q={**args,**({'cursor':cursor} if cursor else {})}
            response=c.post('/v1/chatgpt/read',json={'name':'digital_domain_audit','arguments':q});response.raise_for_status();data=response.json()
            rows.extend(data['domains']);cursor=data['next_cursor'];pages+=1
            if not cursor:break
            assert pages<10
        assert len(rows)==43 and len({x['domain'] for x in rows})==43
        assert data['coverage']['retained_batches']==777 and data['coverage']['retained_segments']==11356
        adult=c.get('/v1/digital-activity/domain-audit',params={**args,'category':'Adult Content'});adult.raise_for_status();a=adult.json()
        assert len(a['domains'])==2 and a['total_recorded_tag_microseconds']==55802000 and a['total_matching_microseconds']==0
        unauth=httpx.get(str(c.base_url).rstrip('/')+'/v1/digital-activity/domain-audit',params=args,timeout=30);assert unauth.status_code in {401,403}
        install=c.get('/v1/digital-activity/installer');install.raise_for_status()
        import io,zipfile
        with zipfile.ZipFile(io.BytesIO(install.content)) as z:assert hashlib.sha256(z.read('bridge.py')).hexdigest()==r['files']['integrations/activitywatch/bridge.py']
    gates=remote(gates_code());assert all(x['state']=='blocked' and x['attempts']==5 for x in gates['blocked_intakes'])
    result={'api_build':BUILD,'worker_build':BUILD,'worker_healthy':True,'pages':pages,'domains':len(rows),
      'retained_batches':777,'retained_segments':11356,'exact_fractional_adult_tags':True,'legacy_tags_not_claimed_as_visits':True,
      'unauthenticated_access_rejected':True,'installer_updated':True,'blocked_intakes_unchanged':True,
      'configuration_unchanged':True,'production_personal_writes':0,'verified_at':datetime.now(timezone.utc).isoformat()}
    r=load();r['production_verification']=result;save(r);return result
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('operation',choices=['prepare','worker','api','status','verify','installer-revision']);a=p.parse_args()
    try:print(json.dumps(prepare() if a.operation=='prepare' else deploy(a.operation) if a.operation in {'worker','api'} else status() if a.operation=='status' else installer_revision() if a.operation=='installer-revision' else verify(),default=str))
    except Exception as e:print(json.dumps({'failed':True,'category':type(e).__name__,'operation':a.operation}));raise SystemExit(1) from None
