"""Current live readback and Google access check, without private content output."""
import argparse,json,os,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'Core'))
from host import load

def verify(path):
    import httpx
    from sqlalchemy import create_engine,select
    from sqlalchemy.orm import Session
    from ahsan_os.settings import Settings
    from ahsan_os.models import ProjectionOutbox,Event
    from ahsan_os.connectors.google import google_credentials
    from googleapiclient.discovery import build
    m,state,c,_=load(path);old=os.environ.copy()
    try:os.environ.update(c['api']);s=Settings(_env_file=None)
    finally:os.environ.clear();os.environ.update(old)
    headers={'Authorization':'Bearer '+c['api']['CORE_SERVICE_SECRET']};base='http://127.0.0.1:'+str(m['api_port'])
    result={}
    with httpx.Client(timeout=25) as client:
        check=client.post(base+'/v1/connections/google/check',headers=headers);check.raise_for_status();result['google_access']=check.json()
        for name in ('today','insights','trends','connections'):
            r=client.get(base+'/v1/dashboard/'+name,headers=headers);r.raise_for_status();d=r.json()
            if name=='today':
                rows=[r for r in d['metrics'] if r['name']=='steps' and r['is_current']]
                result['today']={'date':d['operational_date'],'has_current_step_total':bool(rows),'step_sources':sorted({r['measurement_source'] for r in rows})}
            if name=='insights':result['evidence_brief']={'observations':len(d['evidence_brief']['observations']),'approved_reviews':len(d['evidence_brief']['approved_reviews'])}
            if name=='trends':result['trend_partitions_retained']=all('source_partition' in r for r in d['series'])
            if name=='connections':result['google_statuses']={r['integration']:r['status'] for r in d['connections'] if r['integration'].startswith('google_')}
    engine=create_engine(c['api']['DATABASE_URL'],hide_parameters=True)
    try:
        with Session(engine) as db:
            jobs=list(db.scalars(select(ProjectionOutbox).join(Event,Event.event_id==ProjectionOutbox.event_id).where(Event.user_id==s.user_id,Event.source=='healthysync',ProjectionOutbox.job_type=='event_projection')))
            result['healthy_projection_states']={t:{st:sum(j.target==t and j.status==st for j in jobs) for st in ('pending','completed','blocked','processing')} for t in ('dashboard','sheets','obsidian')}
            from ahsan_os.vault_models import CloudVault,VaultDevice
            vault=db.scalar(select(CloudVault).where(CloudVault.user_id==s.user_id))
            result['notebook_devices']=[{'last_seen_at':str(d.last_seen_at),'acknowledged_cursor':d.acknowledged_cursor,'server_cursor':vault.sequence,'caught_up':d.acknowledged_cursor==vault.sequence} for d in db.scalars(select(VaultDevice).where(VaultDevice.vault_id==vault.vault_id,VaultDevice.revoked_at.is_(None)))] if vault else []
            creds=google_credentials(db,s);service=build('sheets','v4',credentials=creds,cache_discovery=False)
            rows=service.spreadsheets().values().get(spreadsheetId=s.google_sheet_id,range="'Health'!A2:K",valueRenderOption='UNFORMATTED_VALUE').execute().get('values',[])
            owned_ids={r.event_id for r in db.scalars(select(Event).where(Event.user_id==s.user_id,Event.source=='healthysync'))}
            matched=[r for r in rows if len(r)>9 and str(r[9]) in owned_ids]
            result['sheets_independent_readback']={'healthysync_rows':len(matched),'latest_day':max((str(r[0]) for r in matched),default=None)}
    finally:engine.dispose()
    (state/'dashboard-feedback-verification.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    return result

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--manifest',required=True,type=Path)
    try:print(json.dumps(verify(p.parse_args().manifest),indent=2))
    except Exception as e:print(json.dumps({'error':type(e).__name__}));sys.exit(1)
