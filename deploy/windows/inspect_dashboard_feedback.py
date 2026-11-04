"""Read-only feedback diagnosis; output contains no narrative or credentials."""
import argparse, json, os, sys, time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'Core'))
from host import load

def inspect(path):
    import httpx
    from collections import defaultdict
    from sqlalchemy import create_engine,select,func
    from sqlalchemy.orm import Session
    from ahsan_os.settings import Settings
    from ahsan_os.models import Metric,Event,CoachAction,ConnectionStatus,ProjectionOutbox
    from ahsan_os.connectors.google import google_credentials
    m,state,c,_=load(path);old=os.environ.copy()
    try:os.environ.update(c['api']);s=Settings(_env_file=None)
    finally:os.environ.clear();os.environ.update(old)
    output={}
    with httpx.Client(timeout=40) as client:
        for name,args in [('today',''),('trends','?days=30'),('insights',''),('coach','')]:
            started=time.monotonic()
            try:
                r=client.get('http://127.0.0.1:'+str(m['api_port'])+'/v1/dashboard/'+name+args,headers={'Authorization':'Bearer '+c['api']['CORE_SERVICE_SECRET']})
                output[name]={'http':r.status_code,'ms':round((time.monotonic()-started)*1000),'bytes':len(r.content)}
                if r.status_code==200:
                    data=r.json();output[name]['counts']={k:len(v) for k,v in data.items() if isinstance(v,list)}
            except httpx.HTTPError as e:output[name]={'error':type(e).__name__}
        engine=create_engine(c['api']['DATABASE_URL'],hide_parameters=True)
        try:
            with Session(engine) as db:
                groups=db.execute(select(Metric.source,Metric.metric_name,func.count(),func.max(Metric.operational_date)).join(Event,Metric.event_id==Event.event_id).where(Event.user_id==s.user_id).group_by(Metric.source,Metric.metric_name)).all()
                output['health_series']=[{'source':a,'metric':b,'count':n,'latest_date':str(d)} for a,b,n,d in groups if a in ('apple_health','pulshealth','mi_fitness')]
                output['connections']=[{'name':r.integration,'status':r.status,'last_success':str(r.last_success_at),'details':{k:v for k,v in (r.details or {}).items() if k in ('transport','awaiting_snapshot','metrics_received','ignored_by_policy','processing_ms')}} for r in db.scalars(select(ConnectionStatus)) if r.integration in ('healthysync','apple_health','google_drive','google_sheets')]
                output['projection_states']=[{'target':a,'status':b,'count':n} for a,b,n in db.execute(select(ProjectionOutbox.target,ProjectionOutbox.status,func.count()).group_by(ProjectionOutbox.target,ProjectionOutbox.status))]
                creds=google_credentials(db,s)
                if not creds.valid:
                    from google.auth.transport.requests import Request
                    creds.refresh(Request())
                for name,url in [('drive','https://www.googleapis.com/drive/v3/files?pageSize=1&fields=files(id)'),('sheets','https://sheets.googleapis.com/v4/spreadsheets/'+s.google_sheet_id+'?fields=spreadsheetId')]:
                    try:
                        resp=client.get(url,headers={'Authorization':'Bearer '+creds.token})
                        output['google_'+name+'_read']={'http':resp.status_code}
                    except httpx.HTTPError as e:output['google_'+name+'_read']={'error':type(e).__name__}
        finally:engine.dispose()
    (state/'dashboard-feedback-diagnosis.json').write_text(json.dumps(output,indent=2),encoding='utf-8')
    return output

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--manifest',type=Path,required=True)
    try:print(json.dumps(inspect(p.parse_args().manifest),indent=2))
    except Exception as e:print(json.dumps({'error':type(e).__name__}));sys.exit(1)
