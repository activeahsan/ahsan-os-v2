"""Bounded, read-only deployment checks. Never print personal response content."""
import argparse
import json
from pathlib import Path
import sys

REPO=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(REPO/'Core'))
sys.path.insert(0,str(Path(__file__).parent))


def verify(manifest_path):
    import httpx
    from sqlalchemy import create_engine,text
    from host import load
    manifest,state,config,key=load(manifest_path)
    settings=config['api']
    result={}
    headers={'Authorization':'Bearer '+settings['CORE_SERVICE_SECRET']}
    with httpx.Client(timeout=25) as client:
        for label,base in [('loopback','http://127.0.0.1:'+str(manifest['api_port'])),
                           ('public_https',manifest['public_url'])]:
            health=client.get(base+'/healthz');health.raise_for_status()
            denied=client.get(base+'/v1/capabilities')
            if denied.status_code!=401:raise RuntimeError('Unauthenticated request was not rejected')
            caps=client.get(base+'/v1/capabilities',headers=headers);caps.raise_for_status()
            result[label]={'health':health.json()['status'],'unauthenticated_denied':True,
                           'build':caps.json()['build']}
            reads={}
            for name,args in [('quests',{}),('coaching_context',{'date_from':'2026-11-01','date_to':'2026-11-04','limit':1}),('notification_status',{}),('finance_questions',{}),
                              ('checkin_context',{'kind':'morning','on':'2026-11-03'}),
                              ('finance',{'month':'2026-11','currency':'PKR'}),
                              ('journal_list',{})]:
                response=client.post(base+'/v1/chatgpt/read',headers=headers,json={'name':name,'arguments':args})
                reads[name]=response.status_code
            result[label]['read_statuses']=reads
            today=client.get(base+'/v1/dashboard/today',headers=headers);today.raise_for_status()
            links=today.json()
            if not links.get('assistant_url','').startswith('https://chatgpt.com/'):
                raise RuntimeError('Assistant destination unavailable')
            if links.get('notification_channel')!=settings['NOTIFICATION_CHANNEL']:
                raise RuntimeError('Dashboard notification channel mismatch')
            if links['notification_channel']=='discord' and not (links.get('notification_url') or '').startswith('https://discord.com/channels/'):
                raise RuntimeError('Discord reminders link unavailable')
            result[label]['communication_links_verified']=True
    engine=create_engine(settings['DATABASE_URL'],hide_parameters=True)
    try:
        with engine.connect() as conn,conn.begin():
            conn.exec_driver_sql('SET TRANSACTION READ ONLY')
            counts={name:conn.execute(text('SELECT count(*) FROM '+name)).scalar_one()
                    for name in ('events','xp_ledger','vault_documents','vault_revisions','journal_attachments')}
            blocked=conn.execute(text("SELECT job_id,status FROM projection_outbox WHERE job_id IN "
                "('db68033d-3043-4741-b968-4cebcdbdee44','7d693a05-43c9-4b28-a1cf-ec702c76c51e')")).all()
            if len(blocked)!=2 or any(r.status!='blocked' for r in blocked):
                raise RuntimeError('Retained blocked intake check failed')
            result['database']={'counts':counts,'retained_blocked_intakes':2,
                'migration':conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one()}
    finally:engine.dispose()
    (state/'read-verification.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--manifest',required=True,type=Path)
    a=p.parse_args()
    try:print(json.dumps(verify(a.manifest),indent=2))
    except Exception as exc:
        print(json.dumps({'ok':False,'category':type(exc).__name__}));raise SystemExit(1) from None
