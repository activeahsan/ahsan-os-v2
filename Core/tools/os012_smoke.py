"""Deployed-code OS-012 smoke in an ephemeral synthetic database. No real capture."""
import json
from datetime import datetime,timedelta,time,timezone
from zoneinfo import ZoneInfo
from sqlalchemy import create_engine,select,func
from sqlalchemy.orm import Session

def run():
    from ahsan_os.database import Base
    from ahsan_os import models,vault_models
    from ahsan_os.models import Event,XPLedger,CoachAction,utc_now
    from ahsan_os.settings import get_settings
    from ahsan_os.crypto import generate_symmetric_key
    from ahsan_os.services import chatgpt_gateway as g,digital_activity as d
    from ahsan_os.api import app,get_session,get_settings as api_settings
    from fastapi.testclient import TestClient
    s=get_settings().model_copy(update={'user_id':'synthetic-os012-smoke','environment':'test',
        'core_service_secret':'synthetic-scoped-secret','conversation_encryption_key':generate_symmetric_key(),
        'conversation_encryption_key_id':'synthetic-smoke','conversation_legacy_keys':{}})
    engine=create_engine('sqlite+pysqlite:///:memory:',connect_args={'check_same_thread':False},poolclass=__import__('sqlalchemy').pool.StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        def change(op,p,key):
            x=g.prepare(db,s,{'request_id':'os012-smoke-'+key,'items':[{'operation':op,'parameters':p}]});db.commit()
            y=g.confirm(db,s,x['action_id'],x['fingerprint']);db.commit()
            assert g.confirm(db,s,x['action_id'],x['fingerprint'])['result']==y['result']
            return y['result']['results'][0]
        reg=change('digital_enroll',{'label':'Synthetic Windows','own_windows_user_consent':True},'enroll')
        headers={'Authorization':'Bearer '+reg['pairing_token']}
        app.dependency_overrides[get_session]=lambda:db;app.dependency_overrides[api_settings]=lambda:s
        client=TestClient(app)
        try:
            assert client.get('/v1/digital-activity/config').status_code==401
            assert client.get('/v1/system/jobs',headers=headers).status_code==401
            zone=ZoneInfo('Asia/Karachi');on=utc_now().astimezone(zone).date()-timedelta(days=1)
            midnight=datetime.combine(on,time.min,zone).astimezone(timezone.utc)
            for a in [midnight-timedelta(minutes=5),midnight]:
                b=a+timedelta(minutes=5)
                p={'start':a.isoformat(),'end':b.isoformat(),'source':'activitywatch','bridge_version':'1','policy_revision':0,
                    'browser_available':True,'segments':[{'start':a.isoformat(),'end':b.isoformat(),'state':'input_idle','app':'reader.exe','domain':'example.org','changes':1}]}
                r=client.post('/v1/digital-activity/ingest',headers=headers,json=p);assert r.status_code==200
                assert client.post('/v1/digital-activity/ingest',headers=headers,json=p).json()['state']=='already_stored'
                assert client.get('/v1/digital-activity/receipt',headers=headers,params={'start':int(a.timestamp()),'fingerprint':d.canonical_hash(p)}).json()['state']=='already_stored'
            policy=d.policy(db,s);policy['rules']=[{'app':'reader.exe','domain':'','category':'CA Studies'}]
            change('digital_policy',policy,'classify')
            change('screen_time',{'on':str(on),'total_minutes':60,'provenance':'self_reported','source_reference':'Synthetic phone only'},'phone')
            result=g.read(db,s,'digital_activity',{'date_from':str(on-timedelta(days=1)),'date_to':str(on)})
            assert sum(r['input_idle'] for r in result['daily'])==600
            assert sum(r['active'] for r in result['daily'])==0
            assert len(result['iphone']['records'])==1 and 'combined_total' not in result
            assert result['categories'][0]['name']=='CA Studies'
            assert db.scalar(select(func.count()).select_from(Event))==0 and db.scalar(select(func.count()).select_from(XPLedger))==0
            import zipfile,io
            z=client.get('/v1/digital-activity/installer',headers={'Authorization':'Bearer '+s.core_service_secret})
            assert z.status_code==200 and set(zipfile.ZipFile(io.BytesIO(z.content)).namelist())=={'bridge.py','Setup.ps1','Start Setup.cmd','Control.ps1','README.md'}
            change('digital_device',{'device_id':reg['device_id'],'revision':1,'state':'paused'},'pause')
            assert client.post('/v1/digital-activity/ingest',headers=headers,json=p).status_code==403
            return {'synthetic_only':True,'real_pc_capture':False,'http_auth_and_scoped_credential':True,
                'immutable_retry_and_receipt':True,'karachi_midnight_split':True,'input_idle_not_attention':True,
                'classification_preserves_evidence':True,'phone_source_separate':True,'no_events_or_xp':True,
                'installer_zip_complete':True,'pause_enforced':True}
        finally:client.close();app.dependency_overrides.clear();engine.dispose()

if __name__=='__main__':print(json.dumps(run()))
