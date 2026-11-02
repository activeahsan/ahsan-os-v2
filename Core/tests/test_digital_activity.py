"""OS-012 service + real HTTP integration; no live capture/provider/model calls."""
import copy,importlib.util,json,sqlite3
from datetime import datetime,timedelta,timezone
from pathlib import Path
import pytest
from sqlalchemy import select,func
from ahsan_os.models import Event,XPLedger,CoachAction,utc_now
from ahsan_os.services import digital_activity as d,chatgpt_gateway as g
from ahsan_os.services.permissions import save_policy
from test_conversational_notes import cloud
from test_postgres_repair import pg_engine

spec=importlib.util.spec_from_file_location('aw_bridge',Path(__file__).resolve().parents[1]/'integrations/activitywatch/bridge.py')
bridge=importlib.util.module_from_spec(spec);spec.loader.exec_module(bridge)
START=datetime(2026,10,19,18,55,tzinfo=timezone.utc)
def event(start=START,duration=300,**data):return {'id':1,'timestamp':bridge.iso(start),'duration':duration,'data':data}
def raw(start=START):
    return bridge.aggregate(start,start+timedelta(minutes=5),[event(start,app='code.exe',title='NEVER UPLOAD THIS')],[event(start,status='not-afk')],[],d.Policy(revision=0).model_dump())
def change(session,s,op,p,key):
    preview=g.prepare(session,s,{'request_id':key,'items':[{'operation':op,'parameters':p}]});session.commit()
    result=g.confirm(session,s,preview['action_id'],preview['fingerprint']);session.commit()
    return result['result']['results'][0],preview
def enrolled(session,s):return change(session,s,'digital_enroll',{'label':'Synthetic PC','own_windows_user_consent':True},'synthetic-digital-device')[0]

def test_http_ingress_auth_encryption_retry_and_scope(session,cloud):
    from fastapi.testclient import TestClient
    from ahsan_os.api import app,get_session,get_settings
    registration=enrolled(session,cloud);token=registration['pairing_token'];payload=raw()
    app.dependency_overrides[get_session]=lambda:session;app.dependency_overrides[get_settings]=lambda:cloud
    client=TestClient(app);headers={'Authorization':'Bearer '+token}
    try:
        assert client.post('/v1/digital-activity/ingest',json=payload).status_code==401
        assert client.post('/v1/digital-activity/ingest',headers={'Authorization':'Bearer '+cloud.core_service_secret},json=payload).status_code==401
        assert client.get('/v1/events',headers=headers).status_code==401
        assert client.get('/v1/digital-activity/config',headers=headers).status_code==200
        a=client.post('/v1/digital-activity/ingest',headers=headers,json=payload);assert a.status_code==200,a.text
        assert a.json()['state']=='stored_encrypted'
        assert client.post('/v1/digital-activity/ingest',headers=headers,json=payload).json()['state']=='already_stored'
        digest=d.canonical_hash(payload)
        receipt=client.get('/v1/digital-activity/receipt',headers=headers,params={'start':int(START.timestamp()),'fingerprint':digest})
        assert receipt.json()['state']=='already_stored'
        payload['segments'][0]['app']='game.exe'
        assert client.post('/v1/digital-activity/ingest',headers=headers,json=payload).status_code==409
        assert client.post('/v1/digital-activity/ingest',headers=headers,content=b'x'*256001).status_code==413
        assert client.post('/v1/digital-activity/heartbeat',headers=headers,json={'state':'running','buffered':0,'bridge_version':'1'}).status_code==200
        assert d.read(session,cloud,{})['devices'][0]['connection']=='recent'
        stored=session.get(CoachAction,a.json()['batch_id'])
        assert 'code.exe' not in json.dumps(stored.proposal) and 'NEVER UPLOAD' not in json.dumps(stored.proposal)
        assert client.post('/v1/digital-activity/revoke',headers=headers,json={}).json()['state']=='revoked'
        assert client.get('/v1/digital-activity/config',headers=headers).status_code==401
        assert session.scalar(select(func.count()).select_from(XPLedger))==0
        assert session.scalar(select(func.count()).select_from(Event))==0
    finally:app.dependency_overrides.clear()

def test_midnight_history_categories_phone_separate_and_no_xp(session,cloud):
    device=enrolled(session,cloud);row=d.authenticate(session,cloud,device['pairing_token'])
    for start in [START,START+timedelta(minutes=5)]:d.ingest(session,cloud,row,raw(start));session.commit()
    p=d.policy(session,cloud);p['rules']=[{'app':'code.exe','domain':'','category':'CA Studies'}]
    change(session,cloud,'digital_policy',p,'synthetic-policy-change')
    change(session,cloud,'screen_time',{'on':'2026-10-19','total_minutes':60,'provenance':'self_reported','source_reference':'Synthetic phone report'},'synthetic-phone-report')
    result=d.read(session,cloud,{'date_from':'2026-10-19','date_to':'2026-10-20'})
    assert [r['active'] for r in result['daily']]==[300,300]
    assert result['categories'][0]['name']=='CA Studies' and result['categories'][0]['active_seconds']==600
    assert result['iphone']['records'][0]['total_minutes']==60
    assert 'combined_total' not in result and session.scalar(select(func.count()).select_from(XPLedger))==0
    assert result['daily'][0]['untracked_seconds']==0 # starts with actual first observed evidence, not midnight
    assert sum(h['active'] for h in result['hourly'])==600
    # Original minimized evidence isn't overwritten by classification.
    old=session.scalar(select(CoachAction).where(CoachAction.action_type=='digital_batch'))
    assert d.unpack(old.proposal['ciphertext'],cloud)['policy_revision']==0

@pytest.mark.parametrize('mutation',[
    lambda p:p.update(title='private'),
    lambda p:p['segments'][0].update(domain='https://bank.example/private?password=x'),
    lambda p:p['segments'][0].update(app='C:\\Users\\private.exe'),
    lambda p:p['segments'][0].update(start=bridge.iso(START+timedelta(seconds=10))),
    lambda p:p['segments'].append(copy.deepcopy(p['segments'][0])),
    lambda p:p['segments'][0].update(state='unknown',app='code.exe'),
    lambda p:p.update(policy_revision=99),
])
def test_reject_private_malformed_overlapping_or_stale(session,cloud,mutation):
    reg=enrolled(session,cloud);row=d.authenticate(session,cloud,reg['pairing_token']);p=raw();mutation(p)
    with pytest.raises(ValueError):d.ingest(session,cloud,row,p)
    session.rollback()
    assert session.scalar(select(func.count()).select_from(CoachAction).where(CoachAction.action_type=='digital_batch'))==0

def test_paused_foreign_revoked_permissions(session,cloud):
    reg=enrolled(session,cloud);row=d.authenticate(session,cloud,reg['pairing_token'])
    with pytest.raises(PermissionError):d.authenticate(session,cloud.model_copy(update={'user_id':'other-owner'}),reg['pairing_token'])
    change(session,cloud,'digital_device',{'device_id':row.action_id,'revision':1,'state':'paused'},'synthetic-pause')
    with pytest.raises(PermissionError):d.ingest(session,cloud,row,raw())
    session.rollback();save_policy(session,cloud,{'explicit_logging':False},1);session.commit()
    with pytest.raises(ValueError):d.ingest(session,cloud,row,raw())

def test_minimization_idle_media_private_exclusions_and_gaps():
    policy=d.Policy(revision=0).model_dump();afk=[event(status='afk')]
    def collect(w,web=(),afs=afk):return bridge.aggregate(START,START+timedelta(minutes=5),w,afs,web,policy)
    idle=collect([event(app='reader.exe',title='private text')]);assert idle['segments'][0]['state']=='input_idle'
    assert 'private text' not in json.dumps(idle)
    web=[{**event(url='https://example.org/full-path?password=NO',incognito=False,audible=True),'_bucket':'aw-watcher-web-chrome'}]
    media=collect([event(app='chrome.exe')],web);assert media['segments'][0]['state']=='passive_media'
    assert media['segments'][0]['domain']=='example.org' and 'password' not in json.dumps(media)
    web[0]['data']['incognito']=True
    private=collect([event(app='chrome.exe')],web);assert private['segments'][0]['state']=='excluded' and private['segments'][0]['app']==''
    assert collect([event(app='chrome.exe')])['segments'][0]['state']=='excluded'
    assert collect([event(app='keepass.exe')])['segments'][0]['state']=='excluded'
    assert collect([],afs=[])['segments'][0]['state']=='unknown'
    assert collect([event(app='LockApp.exe')])['segments'][0]['state']=='locked'
    # A long-running source event is clipped to exactly this interval.
    old=event(START-timedelta(hours=1),duration=7200,app='code.exe')
    assert collect([old],afs=[event(status='not-afk')])['segments'][0]['end']==bridge.iso(START+timedelta(minutes=5))

def test_offline_buffer_does_not_require_internet_or_store_raw(tmp_path,monkeypatch):
    now=datetime.now(timezone.utc);cursor=bridge.floor(now-timedelta(minutes=30))
    c={'token':'synthetic','windows_user':bridge.getpass.getuser(),'cursor':bridge.iso(cursor),'paired_at':bridge.iso(cursor+timedelta(minutes=6)),'policy_seen':now.timestamp(),
        'cached_config':{'state':'active','policy':d.Policy(revision=0).model_dump()}}
    monkeypatch.setattr(bridge,'HOME',tmp_path);monkeypatch.setattr(bridge,'config',lambda:c)
    monkeypatch.setattr(bridge,'dpapi',lambda v,decode=False:v) # Synthetic-only storage; production DPAPI separately checked.
    monkeypatch.setattr(bridge,'locked',lambda:False)
    monkeypatch.setattr(bridge,'request',lambda *a,**k:(_ for _ in ()).throw(OSError('offline')))
    monkeypatch.setattr(bridge,'snapshot',lambda a,b,p,s:raw(a))
    bridge.tick()
    with sqlite3.connect(tmp_path/'buffer.sqlite') as conn:
        assert conn.execute('SELECT count(*) FROM pending').fetchone()[0]>0
        assert conn.execute('SELECT min(start) FROM pending').fetchone()[0]>=int(bridge.collection_start(bridge.stamp(c['paired_at'])).timestamp())
        assert 'NEVER UPLOAD' not in str(conn.execute('SELECT payload FROM pending').fetchall())

def test_collection_never_starts_before_pairing():
    assert bridge.collection_start(START)==START
    assert bridge.collection_start(START+timedelta(microseconds=1))==START+timedelta(minutes=5)
    assert bridge.collection_start(START+timedelta(minutes=4,seconds=59))==START+timedelta(minutes=5)

def test_installer_uses_configured_backend_not_retired_host(settings):
    import io,zipfile
    from ahsan_os.api import digital_collector_installer
    settings.public_base_url='https://synthetic-desktop.example/'
    response=digital_collector_installer(authorization='Bearer '+settings.core_service_secret,settings=settings)
    with zipfile.ZipFile(io.BytesIO(response.body)) as archive:
        source=archive.read('bridge.py').decode()
    assert "API='https://synthetic-desktop.example'" in source
    assert 'api-production-c68a.up.railway.app' not in source

def test_pre_registration_not_zero_history_and_watchlist(session,cloud):
    reg=enrolled(session,cloud);row=d.authenticate(session,cloud,reg['pairing_token'])
    result=d.read(session,cloud,{'date_from':'2026-10-14','date_to':'2026-10-20'})
    assert all(r['on']>=str(row.created_at.date()) for r in result['daily'])
    p=d.policy(session,cloud);p['watch_domains']=['avoid.example'];change(session,cloud,'digital_policy',p,'watchlist-test')
    payload=raw();payload['policy_revision']=1;payload['segments'][0]['app']='chrome.exe';payload['segments'][0]['domain']='sub.avoid.example'
    payload['acquisition']='owner_approved_import'
    d.ingest(session,cloud,row,payload);session.commit()
    result=d.read(session,cloud,{'date_from':'2026-10-19','date_to':'2026-10-20'})
    assert result['watchlist']['domains']==[{'name':'sub.avoid.example','seconds':300}]
    assert result['watchlist']['notifications_enabled'] is False
    assert session.scalar(select(func.count()).select_from(XPLedger))==0

def test_dpapi_roundtrip_on_actual_windows():
    import os
    if os.name!='nt':pytest.skip('Windows-specific encryption')
    value=b'synthetic DPAPI check';cipher=bridge.dpapi(value)
    assert value not in cipher and bridge.dpapi(cipher,True)==value

def test_pg_device_interval_retry_no_extra_records(pg_engine,cloud):
    from sqlalchemy.orm import Session
    with Session(pg_engine) as session:
        reg=enrolled(session,cloud);row=d.authenticate(session,cloud,reg['pairing_token'])
        a=d.ingest(session,cloud,row,raw());session.commit()
        b=d.ingest(session,cloud,row,raw());session.commit()
        assert a['batch_id']==b['batch_id']
        assert session.scalar(select(func.count()).select_from(Event))==0
