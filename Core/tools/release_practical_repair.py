"""Bounded release verification/activation. No private payloads or credentials in output."""
import argparse
import json
import os
import subprocess
import uuid
import httpx
from tools.verify_staging import _load_secrets
from tools.backup_cloud_snapshot import PROJECT,ENVIRONMENT

BASE='https://api-production-c68a.up.railway.app'
JOBS=['c1148f9b-09d5-40ef-adc1-53b83019502a','45116628-ac9d-43b8-add7-8962ec361efb',
    '9f06969c-c87d-4772-8126-76886ef2e248','661743c6-b93d-4902-8882-7aadfe63825b',
    '15dddb05-9d4e-40e2-a8f7-9360f2418a67']

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--activate',action='store_true')
    parser.add_argument('--retry-sheets',action='store_true')
    args=parser.parse_args()
    secret=_load_secrets()['CORE_SERVICE_SECRET']
    with httpx.Client(base_url=BASE,headers={'Authorization':'Bearer '+secret},timeout=30) as client:
        def read(path):
            response=client.get(path);response.raise_for_status();return response.json()
        caps=read('/v1/capabilities')
        print(json.dumps({'capabilities':caps}))
        if caps.get('contract_version',caps.get('dashboard_contract_version',0))!=3:
            raise RuntimeError('Compatible Core not ready')
        routine=read('/v1/routine')
        if args.activate:
            from ahsan_os.services.routine import RoutinePreferences
            preferences=RoutinePreferences(private_telegram_recall=True).model_dump()
            if routine['preferences']!=preferences:
                response=client.put('/v1/routine',json={'preferences':preferences,'revision':routine['revision']})
                response.raise_for_status();routine=response.json()
            variables=json.loads(subprocess.run([os.environ['AHSAN_RAILWAY_BIN'],'variables','--project',PROJECT,
                '--environment',ENVIRONMENT,'--service','api','--json'],capture_output=True,text=True,check=True).stdout)
            token=variables.get('TELEGRAM_STAGING_BOT_TOKEN') or variables.get('TELEGRAM_BOT_TOKEN')
            with httpx.Client(base_url='https://api.telegram.org/bot'+token,timeout=20) as telegram:
                me=telegram.get('/getMe').json()
                if not me.get('ok') or me['result'].get('username','').lower()!='ahsanosv2stagingbot':
                    raise RuntimeError('Unexpected bot identity; no branding was changed')
                if me['result']['first_name']!='Ahsan OS':
                    renamed=telegram.post('/setMyName',json={'name':'Ahsan OS'}).json()
                    if not renamed.get('ok'):raise RuntimeError('Bot rename failed')
                print(json.dumps({'bot_display_name':telegram.get('/getMe').json()['result']['first_name'],
                    'model_unchanged':variables.get('OPENAI_MODEL'),'hard_ceiling':variables.get('OPENAI_MONTHLY_HARD_CEILING_USD')}))
            preview=client.post('/v1/gamification/repair/preview');preview.raise_for_status()
            print(json.dumps({'historical_xp_preview_count':len(preview.json()['candidates']),
                'historical_xp_applied':False,'preview_id':preview.json()['preview_id']}))
        print(json.dumps({'routine':routine['preferences'],'revision':routine['revision']}))
        today=read('/v1/dashboard/today')
        latest=today.get('latest_sleep') or {}
        print(json.dumps({'latest_sleep':{k:latest.get(k) for k in ['value','measurement_label','date','observed_at','stale']},
            'health_capability_count':len(read('/v1/health/capabilities')['capabilities'])}))
        if args.retry_sheets:
            for identity in JOBS:
                response=client.post('/v1/commands',json={'operation':'retry_job','parameters':{'job_id':identity},
                    'source_event_id':'repair-20261014:'+identity,'confirmed':True})
                print(json.dumps({'job_id':identity,'retry_http':response.status_code,
                    'result_type':response.json().get('type')}))
        rows=read('/v1/system/jobs').get('jobs',[])
        print(json.dumps({'targeted_sheets_jobs':[{k:r.get(k) for k in ['job_id','status','attempts','error_category']}
            for r in rows if r.get('job_id') in JOBS]}))

if __name__=='__main__':main()
