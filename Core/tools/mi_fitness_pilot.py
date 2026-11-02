"""Loopback-only consent/sign-in and encrypted seven-day preview. Not a sync daemon."""
from __future__ import annotations

import argparse
import hmac
import json
import logging
import secrets
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path

from ahsan_os.connectors.mi_fitness_pilot import XiaomiPilot,PilotError
from ahsan_os.crypto import encrypt_secret,read_key

ROOT=Path(__file__).resolve().parents[1]
MAGIC=b'AHSAN-MI-PREVIEW-1\0'
MESSAGES={
    'expired':'Sign-in expired. Close and restart this pilot before trying again.',
    'authorization_required':'Xiaomi did not provide a usable account authorization. Nothing was imported.',
    'account_mismatch':'Xiaomi returned a different account. The preview was stopped.',
    'unsafe_destination':'An unexpected server address was rejected. Nothing was imported.',
    'unsupported_response':'The returned format needs investigation. Nothing was imported.',
    'provider_unavailable':'Xiaomi is unavailable or requires an interactive challenge. No protection was bypassed.',
    'rate_limited':'Xiaomi requested a pause. No automatic retry was made.',
    'request_limit':'The bounded pilot request limit was reached. No automatic retry was made.',
    'response_limit':'The response exceeded the pilot size limit. Nothing was imported.',
    'invalid_input':'Confirm the consent and signed-in account before running the preview.',
}

# Preserve JavaScript escapes (especially \n in quoted preview strings).
PAGE=r'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Ahsan OS — Xiaomi read-only pilot</title>
<style>body{font:16px/1.6 system-ui;margin:0;background:#101624;color:#edf2ff}main{max-width:800px;margin:auto;padding:28px}h1{font-size:28px}section{border:1px solid #3b4760;border-radius:16px;padding:20px;margin:16px 0}button,a{font:inherit;color:inherit}button{background:#6659d9;border:0;border-radius:9px;padding:12px;cursor:pointer;min-height:44px}button:disabled{opacity:.5;cursor:default}button.secondary{background:#33425e}label{display:block;margin:16px 0}input{margin-right:12px}button:focus-visible,a:focus-visible,input:focus-visible{outline:3px solid #88e5c5;outline-offset:3px}a{color:#a8b5ff}#qr{width:240px;max-width:100%;background:white}#result{white-space:pre-wrap;overflow-wrap:anywhere}.muted{color:#b4bed2}.record{border-bottom:1px solid #3b4760;padding:14px 0}.record:last-child{border:0}@media(prefers-reduced-motion:reduce){*{scroll-behavior:auto!important}}@media(max-width:380px){main{padding:14px}h1{font-size:23px}section{padding:14px}}</style>
<main><p class="muted">Ahsan OS · local compatibility check · Pakistan app region</p><h1>Preview Xiaomi sleep data safely</h1><section><h2>Before connecting</h2><p>This uses an <strong>unofficial read-only cloud protocol</strong>. Xiaomi sign-in can issue an account-level token, broader than health-only access. Only authorize your own account.</p><p>The token stays in this process for one preview. It is not saved or sent to AI. The seven-day sleep preview is encrypted locally. No dashboard records, XP, calendar entries or existing sync settings will change.</p><label><input id="consent" type="checkbox">I authorize this local pilot to read seven days of sleep data from my own Xiaomi account.</label><button id="start" disabled>Start official Xiaomi sign-in</button><p>Enter any password only on Xiaomi’s HTTPS website—not in this page or this chat.</p></section>
<section id="signin" hidden><h2>Authorize with Xiaomi</h2><p>Use the official sign-in link, or scan with an appropriate Xiaomi app. Confirm that the address is an HTTPS Xiaomi account page. Complete any login/challenge yourself.</p><img id="qr" alt="Xiaomi sign-in QR code"><p><a id="login" target="_blank" rel="noreferrer noopener">Open official Xiaomi sign-in</a></p><button id="check" class="secondary">Check authorization</button><p class="muted">The pilot does not bypass CAPTCHAs or security checks.</p></section>
<section id="authorized" hidden><h2>Verify the account</h2><p id="account"></p><label><input id="owner" type="checkbox">This is the Xiaomi account used by my Mi Fitness app.</label><button id="preview" disabled>Fetch one seven-day sleep preview</button></section>
<section><h2>Status and preview</h2><p id="status" role="status">Not connected. Existing Apple Health/PulsHealth sync is unchanged.</p><div id="result"></div><p class="muted">A successful fetch is not proof that every band metric is available. Raw stage codes remain unlabelled until validated against Mi Fitness.</p></section><button id="disconnect" class="secondary">Disconnect and stop pilot</button></main>
<script>const csrf='__CSRF__';const el=id=>document.getElementById(id);let busy=false;
async function call(path,body={}){if(busy)return null;busy=true;try{const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-Pilot-CSRF':csrf},body:JSON.stringify(body)});const d=await r.json();if(!r.ok)throw new Error(d.message||'The pilot stopped safely.');return d;}catch(e){el('status').textContent=e.message;return null;}finally{busy=false;}}
el('consent').onchange=()=>el('start').disabled=!el('consent').checked;
el('start').onclick=async()=>{el('start').disabled=true;el('status').textContent='Requesting official Xiaomi sign-in…';const d=await call('/start',{consent:el('consent').checked});if(d){el('qr').src=d.image;el('login').href=d.login_url;el('signin').hidden=false;el('status').textContent='Waiting for you to authorize with Xiaomi. No sleep data has been requested.';}else el('start').disabled=!el('consent').checked;};
el('check').onclick=async()=>{const d=await call('/poll');if(!d)return;if(d.status==='authorized'){el('account').textContent='Signed-in Xiaomi account ends in '+d.account_suffix+'.';el('authorized').hidden=false;el('signin').hidden=true;el('status').textContent='Authorized in memory. Confirm that this is your Mi Fitness account.';}else el('status').textContent='Still waiting. Finish sign-in on the official Xiaomi page, then check again.';};
el('owner').onchange=()=>el('preview').disabled=!el('owner').checked;
el('preview').onclick=async()=>{el('preview').disabled=true;el('status').textContent='Reading at most seven days. Checking known regional backends without guessing PK…';const d=await call('/preview',{owner_confirmed:el('owner').checked});el('authorized').hidden=true;if(!d)return;el('status').textContent=d.preview.length?'Encrypted preview saved. Nothing was imported. Account authorization has been cleared.':'No sleep records found. Nothing was imported. Account authorization has been cleared.';const header=document.createElement('p');header.textContent='Backend: '+(d.region||'not identified')+' · '+d.preview.length+' unique records'+(d.truncated?' · INCOMPLETE — page limit reached':'');el('result').replaceChildren(header);for(const row of d.preview){const p=document.createElement('p');p.className='record';p.textContent='UTC start: '+(row.start_utc??'unavailable')+'\nUTC end: '+(row.end_utc??'unavailable')+'\nElapsed interval: '+(row.elapsed_minutes??'unavailable')+' minutes (not automatically measured sleep)\nReported duration field: '+(row.reported_duration_raw??'unavailable')+' (unit needs verification)\nReported score: '+(row.reported_score_raw??'unavailable')+'\nRaw stage codes: '+(row.stage_codes.join(', ')||'not returned')+'\nStage labels are NOT verified.';el('result').append(p);}const footer=document.createElement('p');footer.textContent='Compare these nights with Mi Fitness before approving an import. Continuous polling remains disabled.';el('result').append(footer);};
el('disconnect').onclick=async()=>{const d=await call('/disconnect');if(d){el('status').textContent='Disconnected. This local pilot has stopped.';for(const b of document.querySelectorAll('button'))b.disabled=true;el('signin').hidden=true;el('authorized').hidden=true;}};</script></html>'''


def persist_preview(result,key,target):
    # Keep returned data, never the client's login/session object.
    def reject_auth_fields(value):
        if isinstance(value,dict):
            for name,item in value.items():
                if str(name).lower().replace('_','') in {'passtoken','servicetoken','ssecurity','authorization','cookie','cookies','password'}:
                    raise PilotError('unsupported_response')
                reject_auth_fields(item)
        elif isinstance(value,list):
            for item in value:reject_auth_fields(item)
        elif isinstance(value,str) and value.lstrip().startswith(('{','[')):
            try:parsed=json.loads(value)
            except (ValueError,RecursionError):return
            reject_auth_fields(parsed)
    reject_auth_fields(result)
    encoded=json.dumps(result,sort_keys=True,separators=(',',':')).encode()
    target.mkdir(parents=True,exist_ok=True)
    path=target/(uuid.uuid4().hex+'.aospilot')
    with path.open('xb') as handle:handle.write(MAGIC+encrypt_secret(encoded,key))
    return path


def make_server(port,key,target,*,client_factory=XiaomiPilot):
    state={'client':None,'csrf':secrets.token_urlsafe(32),'created':time.monotonic(),'last_poll':0,
           'consented':False,'used':False,'start_attempts':0,'login_started':False}
    lock=threading.Lock()
    origins={f'http://127.0.0.1:{port}',f'http://localhost:{port}'}
    hosts={f'127.0.0.1:{port}',f'localhost:{port}'}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def log_error(self,*args):pass
        def reply(self,status,body,kind='application/json'):
            content=json.dumps(body).encode() if kind=='application/json' else body
            self.send_response(status);self.send_header('Content-Type',kind)
            self.send_header('Content-Length',str(len(content)));self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff');self.send_header('Referrer-Policy','no-referrer')
            self.send_header('Content-Security-Policy',"default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers();self.wfile.write(content)
        def trusted(self,write=False):
            if self.headers.get('Host') not in hosts:return False
            origin=self.headers.get('Origin')
            if origin and origin not in origins:return False
            if self.headers.get('Sec-Fetch-Site')=='cross-site':return False
            if write:
                return origin in origins and hmac.compare_digest(self.headers.get('X-Pilot-CSRF',''),state['csrf'])
            return True
        def do_GET(self):
            if not self.trusted():self.reply(403,{'message':'Local access only.'});return
            if self.path!='/':self.reply(404,{'message':'Not available.'});return
            self.reply(200,PAGE.replace('__CSRF__',state['csrf']).encode(),'text/html; charset=utf-8')
        def do_POST(self):
            self.connection.settimeout(10)
            if not self.trusted(True):
                # Drain only a tiny, explicitly sized body before closing. On
                # Windows an unread body can turn a safe 403 into a TCP reset.
                try:rejected_size=int(self.headers.get('Content-Length','0'))
                except ValueError:rejected_size=0
                if 0<rejected_size<=2048:
                    self.connection.settimeout(5)
                    try:self.rfile.read(rejected_size)
                    except OSError:pass
                self.reply(403,{'message':'The local session changed or this request is not trusted. Reload the pilot page before trying again.'});return
            if self.headers.get('Content-Type')!='application/json':self.reply(415,{'message':'JSON required.'});return
            try:size=int(self.headers.get('Content-Length','0'))
            except ValueError:self.reply(400,{'message':'Invalid request.'});return
            if not 0<size<=2048:self.reply(413,{'message':'Request size rejected.'});return
            if not lock.acquire(blocking=False):self.reply(409,{'message':'A pilot request is already running.'});return
            try:
                payload=json.loads(self.rfile.read(size))
                if not isinstance(payload,dict):raise PilotError('invalid_input')
                if time.monotonic()-state['created']>1200:raise PilotError('expired')
                if self.path=='/start':
                    if payload!={'consent':True} or state['login_started'] or state['used']:raise PilotError('invalid_input')
                    # One explicit retry after failed initialization; no automatic
                    # retry, new deadline, or reset of the client's request budget.
                    if state['start_attempts']>=2:raise PilotError('request_limit')
                    state['start_attempts']+=1;state['consented']=True
                    if state['client'] is None:
                        state['client']=client_factory()
                        if isinstance(state['client'],XiaomiPilot):
                            state['client']._deadline=min(state['client']._deadline,state['created']+1200)
                    result=state['client'].start_login()
                    state['login_started']=True
                elif self.path=='/poll':
                    if payload or not state['client'] or state['used']:raise PilotError('invalid_input')
                    if time.monotonic()-state['last_poll']<4:result={'status':'waiting'}
                    else:state['last_poll']=time.monotonic();result=state['client'].poll_login()
                elif self.path=='/preview':
                    if payload!={'owner_confirmed':True} or not state['client'] or state['used']:raise PilotError('invalid_input')
                    state['used']=True
                    try:
                        result=state['client'].preview_sleep()
                        persist_preview(result,key,target)
                        result={k:v for k,v in result.items() if k!='raw_records'}
                    finally:state['client'].close();state['client']=None
                elif self.path=='/disconnect':
                    if payload:raise PilotError('invalid_input')
                    if state['client']:state['client'].close();state['client']=None
                    result={'status':'disconnected'}
                    threading.Thread(target=self.server.shutdown,daemon=True).start()
                else:self.reply(404,{'message':'Not available.'});return
                self.reply(200,result)
            except PilotError as error:
                self.reply(409,{'message':MESSAGES[error.code],'category':error.code})
            except Exception:
                self.reply(502,{'message':MESSAGES['unsupported_response'],'category':'unsupported_response'})
            finally:lock.release()
    server=ThreadingHTTPServer(('127.0.0.1',port),Handler)
    server.timeout=1
    server._pilot_state=state
    # A bounded process, not an unattended sync. Expiry clears account secrets.
    def expire():
        time.sleep(1200)
        with lock:
            if state['client']:state['client'].close();state['client']=None
        server.shutdown()
    threading.Thread(target=expire,daemon=True).start()
    return server


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=4331)
    args=parser.parse_args()
    if not 1024<=args.port<=65535:raise SystemExit('Use a non-privileged loopback port.')
    for name in ('httpx','httpcore'):logging.getLogger(name).setLevel(logging.CRITICAL)
    key=read_key(ROOT/'data'/'keys'/'backup_encryption.key')
    # Fail closed before allowing sign-in if encryption/recovery material is invalid.
    encrypt_secret(b'encryption-check',key)
    server=make_server(args.port,key,ROOT/'data'/'mi-fitness-pilot'/'previews')
    print(f'Local read-only Xiaomi pilot: http://127.0.0.1:{args.port}',flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:
        client=server._pilot_state['client']
        if client:client.close()
        server.server_close()

if __name__=='__main__':main()
