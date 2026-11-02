"""Bounded approved release verification; no real telemetry or credential enrollment."""
import json
from pathlib import Path
import httpx
from tools.backup_cloud_snapshot import ROOT
from tools.cloud_restore_access import access
from tools.resume_cloud_services import execute
from tools.verify_staging import _load_secrets
from ahsan_os.services.conversation_contract import BUILD

def main():
    folder=ROOT/'data/monitoring/os012-20261020';folder.mkdir(exist_ok=True)
    with access() as identity:
        smoke=execute(identity,(ROOT/'tools/os012_smoke.py').read_text(),timeout=90)
    base='https://api-production-c68a.up.railway.app'
    with httpx.Client(base_url=base,headers={'Authorization':'Bearer '+_load_secrets()['CORE_SERVICE_SECRET']},timeout=30) as client:
        caps=client.get('/v1/capabilities');caps.raise_for_status()
        connections=client.get('/v1/connections/status');connections.raise_for_status()
        worker=next(x for x in connections.json()['connections'] if x['integration']=='cloud_worker')
        digital=client.post('/v1/chatgpt/read',json={'name':'digital_activity','arguments':{}});digital.raise_for_status()
        jobs=client.get('/v1/system/jobs?limit=100');jobs.raise_for_status()
        download=client.get('/v1/digital-activity/installer');download.raise_for_status()
        import io,zipfile,hashlib
        z=zipfile.ZipFile(io.BytesIO(download.content))
        expected={name:hashlib.sha256((ROOT/'integrations/activitywatch'/name).read_bytes()).hexdigest() for name in ('bridge.py','Setup.ps1','Start Setup.cmd','Control.ps1','README.md')}
        actual={name:hashlib.sha256(z.read(name)).hexdigest() for name in z.namelist()}
        assert expected==actual
        public=client.get('/v1/digital-activity/installer',headers={'Authorization':''})
        assert public.status_code==401
        row=digital.json()
        facts={'build':caps.json()['build'],'worker_status':worker['status'],'worker_build':worker.get('details',{}).get('build'),
            'worker_mode':worker.get('details',{}).get('execution_mode'),'private_read_http':digital.status_code,
            'actual_registered_devices':len(row['devices']),'real_pc_collection_claimed':False,
            'iphone_source_separate':'iphone' in row,'installer_authenticated_http':download.status_code,
            'installer_unauthenticated_http':public.status_code,'installer_matches_tested_sources':True,
            'installer_sha256':hashlib.sha256(download.content).hexdigest(),'queue_returned':len(jobs.json()['jobs']),
            'queue_truncated':jobs.json().get('possibly_truncated',False)}
        assert facts['build']==facts['worker_build']==BUILD and facts['worker_status']=='healthy'
    result={'synthetic_smoke':smoke,'production':facts,'installer_file_sha256':expected}
    (folder/'production-verification.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result))
if __name__=='__main__':main()
