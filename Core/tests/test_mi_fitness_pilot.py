import base64
import hashlib
import json
import re
import shutil
import subprocess
from datetime import datetime,timezone
import threading

import httpx
import pytest
from ahsan_os.connectors.mi_fitness_pilot import (
    XiaomiPilot,PilotError,validate_url,rc4_drop1024,summarize_sleep,MAX_RESPONSE)
from ahsan_os.crypto import generate_symmetric_key,decrypt_secret
from tools.mi_fitness_pilot import make_server,persist_preview,MAGIC,PAGE


def test_pilot_page_script_parses_and_consent_enables_button_without_authorizing():
    node=shutil.which('node')
    if not node:pytest.fail('Node is required to validate the pilot page JavaScript.')
    script=re.search(r'<script>(.*?)</script>',PAGE,re.S).group(1)
    parsed=subprocess.run([node,'--check'],input=script,text=True,encoding='utf-8',
                          capture_output=True,timeout=10)
    assert parsed.returncode==0,parsed.stderr
    # Plain JavaScript unit fixture, not a browser or an account sign-in.
    fixture=r'''
const assert=require('node:assert/strict');
const elements=new Map();
global.document={getElementById(id){
  if(!elements.has(id))elements.set(id,{checked:false,disabled:id==='start'||id==='preview'});
  return elements.get(id);
}};
let networkCalls=0;
global.fetch=()=>{networkCalls++;throw new Error('No provider calls permitted in this test');};
'''
    checks=r'''
assert.equal(el('start').disabled,true);
el('consent').checked=true;el('consent').onchange();
assert.equal(el('start').disabled,false);
el('consent').checked=false;el('consent').onchange();
assert.equal(el('start').disabled,true);
assert.equal(networkCalls,0);
'''
    executed=subprocess.run([node],input=fixture+script+checks,text=True,encoding='utf-8',
                            capture_output=True,timeout=10)
    assert executed.returncode==0,executed.stderr


@pytest.mark.parametrize('url',[
    'http://account.xiaomi.com/login','https://account.xiaomi.com.evil.example/login',
    'https://evil.example/?next=account.xiaomi.com','https://user@account.xiaomi.com/login',
    'https://account.xiaomi.com:8443/login','https://pk.hlth.io.mi.com/data','file:///tmp/login',
    'https://account.xiaomi.com/\r\nunsafe'])
def test_pilot_rejects_unsafe_destinations(url):
    with pytest.raises(PilotError,match='unsafe_destination'):validate_url(url)


def test_pilot_wire_crypto_round_trip_and_sensitive_exception_is_redacted():
    key=bytes(range(32));payload=b'synthetic wire payload'
    assert rc4_drop1024(key,rc4_drop1024(key,payload))==payload
    # RFC 6229, 40-bit key 0102030405, keystream offset 1024.
    assert rc4_drop1024(bytes.fromhex('0102030405'),bytes(16)).hex()=='30abbcc7c20b01609f23ee2d5f6bb7df'
    def denied(request):raise httpx.ConnectError('secret account token must never escape',request=request)
    pilot=XiaomiPilot(transport=httpx.MockTransport(denied))
    with pytest.raises(PilotError) as error:pilot.start_login()
    assert str(error.value)=='provider_unavailable'
    pilot.close()


def test_pilot_preview_keeps_zeroes_and_unknown_stages_unknown():
    payload={'bedtime':1791900000,'wake_up_time':1791918600,'duration':310,'sleep_score':0,
        'items':[{'state':999,'start_time':1791900000,'end_time':1791900600}]}
    record={'time':1791918600,'value':json.dumps(payload)}
    rows=summarize_sleep([record,record,{'time':1,'value':'not JSON'}])
    assert len(rows)==2
    assert rows[0]['elapsed_minutes']==310 and rows[0]['reported_score_raw']==0
    assert rows[0]['stage_codes']==['999'] and not rows[0]['stage_labels_verified']
    assert rows[1]['reported_duration_raw'] is None and rows[1]['start_utc'] is None


def test_pilot_preview_encrypts_raw_evidence_without_credentials(tmp_path):
    key=generate_symmetric_key();payload={'raw_records':[{'value':'synthetic health marker'}],
        'canonical_imported':False,'preview':[]}
    path=persist_preview(payload,key,tmp_path)
    data=path.read_bytes()
    assert data.startswith(MAGIC) and b'synthetic health marker' not in data
    assert json.loads(decrypt_secret(data[len(MAGIC):],key))==payload
    with pytest.raises(PilotError,match='unsupported_response'):
        persist_preview({'raw_records':[{'value':'{"passToken":"synthetic-secret"}'}]},key,tmp_path)


def test_pilot_region_detection_is_bounded_and_clears_one_use_authorization():
    pilot=XiaomiPilot();pilot._credentials=('12345','synthetic-secret')
    pilot._login_health=lambda:None
    calls=[]
    def read(region,payload):
        calls.append((region,payload))
        if region=='sg':raise PilotError('authorization_required')
        return {'data_list':[{'value':{'duration':310}}] if region=='i2' else [],'has_more':False}
    pilot._read=read
    result=pilot.preview_sleep(datetime(2026,10,14,12,tzinfo=timezone.utc))
    assert result['region']=='i2' and [r for r,p in calls]==['sg','i2']
    assert not result['canonical_imported'] and pilot._credentials is None
    assert all(p['key']=='sleep' and p['end_time']-p['start_time']==7*86400 for r,p in calls)
    pilot.close()


def test_pilot_real_encrypted_read_flow_does_not_send_account_token_to_health():
    security=b's'*16;uid='12345';token='synthetic-account-token';seen=[]
    def response(request):
        seen.append(request)
        if request.url.host=='account.xiaomi.com':
            return httpx.Response(200,text='&&&START&&&'+json.dumps({'userId':uid,
                'ssecurity':base64.b64encode(security).decode(),
                'location':'https://sts.hlth.io.mi.com/sts?synthetic=1'}))
        if request.url.host=='sts.hlth.io.mi.com':
            assert token not in str(request.headers)
            return httpx.Response(200,headers={'set-cookie':'serviceToken=synthetic-service; Secure'})
        from urllib.parse import parse_qs
        form=parse_qs(request.content.decode())
        nonce=base64.b64decode(form['_nonce'][0]);signed=hashlib.sha256(security+nonce).digest()
        payload=json.loads(rc4_drop1024(signed,base64.b64decode(form['data'][0])))
        assert payload['key']=='sleep' and token not in str(request.headers)
        raw=json.dumps({'code':0,'result':{'data_list':[{'value':{'duration':310}}],'has_more':False}}).encode()
        return httpx.Response(200,content=base64.b64encode(rc4_drop1024(signed,raw)))
    pilot=XiaomiPilot(transport=httpx.MockTransport(response));pilot._credentials=(uid,token)
    result=pilot.preview_sleep(datetime(2026,10,14,12,tzinfo=timezone.utc))
    assert len(seen)==3 and result['region']=='sg'
    assert token not in json.dumps(result) and pilot._credentials is None
    pilot.close()


def test_pilot_rejects_oversized_response_and_never_follows_redirects():
    pilot=XiaomiPilot(transport=httpx.MockTransport(lambda r:httpx.Response(200,content=b'x'*(MAX_RESPONSE+1))))
    with pytest.raises(PilotError,match='response_limit'):pilot.start_login()
    pilot.close()
    pilot=XiaomiPilot(transport=httpx.MockTransport(lambda r:httpx.Response(302,headers={'location':'https://evil.example'})))
    with pytest.raises(PilotError,match='provider_unavailable'):pilot.start_login()
    pilot.close()


@pytest.mark.loopback_http
def test_local_pilot_requires_origin_csrf_and_explicit_consent(tmp_path):
    # Reserve an ephemeral loopback port; no external providers are contacted.
    import socket
    with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    calls=[]
    class Fake:
        def start_login(self):calls.append('start');return {'status':'waiting'}
        def close(self):pass
    server=make_server(port,generate_symmetric_key(),tmp_path,client_factory=Fake)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{port}',trust_env=False) as client:
            page=client.get('/');assert page.status_code==200
            assert client.get('/',headers={'Host':'evil.example'}).status_code==403
            assert client.post('/start',json={'consent':True}).status_code==403
            headers={'Origin':f'http://127.0.0.1:{port}','X-Pilot-CSRF':server._pilot_state['csrf']}
            assert client.post('/start',headers=headers,json={'consent':False}).status_code==409
            assert calls==[]
            assert client.post('/start',headers=headers,json={'consent':True}).status_code==200
            assert calls==['start']
            assert client.post('/start',headers=headers,json={'consent':True}).status_code==409
            assert client.post('/preview',headers=headers,json={'owner_confirmed':False}).status_code==409
    finally:server.shutdown();server.server_close();thread.join(timeout=2)


@pytest.mark.loopback_http
def test_failed_sign_in_allows_only_one_explicit_retry_with_same_client(tmp_path):
    import socket
    with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    clients=[]
    class Unavailable:
        def __init__(self):self.attempts=0;clients.append(self)
        def start_login(self):
            self.attempts+=1
            raise PilotError('provider_unavailable')
        def close(self):pass
    server=make_server(port,generate_symmetric_key(),tmp_path,client_factory=Unavailable)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        origin=f'http://127.0.0.1:{port}'
        headers={'Origin':origin,'X-Pilot-CSRF':server._pilot_state['csrf']}
        with httpx.Client(base_url=origin,trust_env=False) as client:
            for _ in range(2):
                response=client.post('/start',headers=headers,json={'consent':True})
                assert response.json()['category']=='provider_unavailable'
            response=client.post('/start',headers=headers,json={'consent':True})
            assert response.json()['category']=='request_limit'
        assert len(clients)==1 and clients[0].attempts==2
        assert not server._pilot_state['login_started']
    finally:server.shutdown();server.server_close();thread.join(timeout=2)
