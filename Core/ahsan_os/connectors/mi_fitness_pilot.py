"""Disabled-by-default Xiaomi compatibility pilot, never a canonical-data writer.

Protocol adapted from HUAYUE1024/mi-fitness-mcp-cn at
1767b4921ad94e38a68ac77cbb0bdf809a92864d (MIT; see docs/mi-fitness-pilot.md).
No community package/server is installed. Account tokens remain in memory.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import secrets
import struct
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx

REGIONS = ('sg', 'i2', 'de', 'us', 'ru', 'cn')
READ_PATH = '/app/v1/data/get_fitness_data_by_time'
LOGIN_PREFIX = '&&&START&&&'
MAX_RESPONSE = 2 * 1024 * 1024
MAX_REQUESTS = 24


class PilotError(Exception):
    """Only a bounded, content-free category may leave the protocol boundary."""
    def __init__(self, code):
        if code not in {'provider_unavailable','authorization_required','unsupported_response',
                        'unsafe_destination','response_limit','request_limit','expired',
                        'invalid_input','account_mismatch','rate_limited'}:
            code='unsupported_response'
        self.code=code
        super().__init__(code)


def validate_url(url, *, account_only=False):
    if not isinstance(url,str) or len(url)>8192 or any(ord(c)<32 for c in url):
        raise PilotError('unsafe_destination')
    try:
        parts=urlsplit(url)
        allowed = parts.hostname=='account.xiaomi.com' or bool(parts.hostname and
            parts.hostname.endswith('.account.xiaomi.com'))
        if not account_only:
            hosts={'hlth.io.mi.com','sts.hlth.io.mi.com','sts.api.io.mi.com'}
            hosts.update(r+'.hlth.io.mi.com' for r in REGIONS if r!='cn')
            allowed=allowed or parts.hostname in hosts
        if parts.scheme!='https' or parts.port not in (None,443) or parts.username or parts.password or parts.fragment or not allowed:
            raise PilotError('unsafe_destination')
    except ValueError:
        raise PilotError('unsafe_destination') from None
    return url


def rc4_drop1024(key, payload):
    """Xiaomi's legacy wire protocol, NOT used for local encryption."""
    if not key:raise PilotError('invalid_input')
    state=list(range(256));j=0
    for i in range(256):
        j=(j+state[i]+key[i%len(key)])%256
        state[i],state[j]=state[j],state[i]
    i=j=0;result=bytearray()
    for position in range(1024+len(payload)):
        i=(i+1)%256;j=(j+state[i])%256
        state[i],state[j]=state[j],state[i]
        byte=state[(state[i]+state[j])%256]
        if position>=1024:result.append(payload[position-1024]^byte)
    return bytes(result)


def signature(path, values, key):
    parts=['POST',path,'data='+values['data']]
    if 'rc4_hash__' in values:parts.append('rc4_hash__='+values['rc4_hash__'])
    parts.append(base64.b64encode(key).decode())
    return base64.b64encode(hashlib.sha1('&'.join(parts).encode()).digest()).decode()


def json_object(raw):
    try:
        text=raw.decode('utf-8')
        if text.startswith(LOGIN_PREFIX):text=text[len(LOGIN_PREFIX):]
        value=json.loads(text)
        if not isinstance(value,dict):raise ValueError()
        return value
    except (ValueError,UnicodeError,RecursionError):
        raise PilotError('unsupported_response') from None


class XiaomiPilot:
    def __init__(self, *, transport=None, clock=time.monotonic):
        self._client=httpx.Client(transport=transport,timeout=httpx.Timeout(20,connect=10),
            follow_redirects=False,trust_env=False,
            headers={'User-Agent':'AhsanOS-read-only-compatibility-pilot/1'})
        self._clock=clock
        self._qr=None;self._credentials=None;self._security=b'';self._cookies=''
        self._deadline=clock()+1200;self._requests=0
        self._polls=0;self._last_poll=-100

    def close(self):
        self._credentials=None;self._security=b'';self._cookies='';self._qr=None
        self._client.cookies.clear();self._client.close()

    def _request(self, method, url, *, timeout=None, **kwargs):
        validate_url(url)
        if self._clock()>self._deadline:raise PilotError('expired')
        self._requests+=1
        if self._requests>MAX_REQUESTS:raise PilotError('request_limit')
        try:
            # Every response is streamed and bounded, including login and images.
            with self._client.stream(method,url,timeout=timeout or 20,**kwargs) as response:
                if response.status_code in (401,403):raise PilotError('authorization_required')
                if response.status_code==429:raise PilotError('rate_limited')
                if response.status_code!=200:raise PilotError('provider_unavailable')
                raw=bytearray()
                for chunk in response.iter_bytes():
                    if self._clock()>self._deadline:raise PilotError('expired')
                    if len(raw)+len(chunk)>MAX_RESPONSE:raise PilotError('response_limit')
                    raw.extend(chunk)
                return bytes(raw),response.headers
        except httpx.HTTPError:
            raise PilotError('provider_unavailable') from None

    def start_login(self):
        self._credentials=None;self._security=b'';self._cookies='';self._client.cookies.clear()
        params={'_qrsize':'300','qs':'%3Fsid%3Dxiaomiio%26_json%3Dtrue',
            'callback':'https://sts.api.io.mi.com/sts','_hasLogo':'false','sid':'xiaomiio',
            'serviceParam':'','_locale':'en_US','_dc':str(int(time.time()*1000))}
        raw,_=self._request('GET','https://account.xiaomi.com/longPolling/loginUrl',params=params)
        data=json_object(raw)
        try:
            image=validate_url(data['qr'],account_only=True)
            poll=validate_url(data['lp'],account_only=True)
            link=validate_url(data['loginUrl'],account_only=True)
            seconds=min(300,max(30,int(data.get('timeout',180))))
        except (KeyError,ValueError,TypeError):raise PilotError('unsupported_response') from None
        png,_=self._request('GET',image)
        if not png.startswith(b'\x89PNG\r\n\x1a\n'):raise PilotError('unsupported_response')
        self._qr={'poll':poll,'expires':self._clock()+seconds}
        return {'status':'waiting','image':'data:image/png;base64,'+base64.b64encode(png).decode(),
                'login_url':link,'expires_in':seconds}

    def poll_login(self):
        if self._credentials:return {'status':'authorized','account_suffix':self._credentials[0][-4:]}
        if not self._qr or self._clock()>self._qr['expires']:raise PilotError('expired')
        if self._clock()-self._last_poll<4:return {'status':'waiting'}
        self._last_poll=self._clock();self._polls+=1
        if self._polls>60:raise PilotError('request_limit')
        # Waiting must not consume the bounded health/login request allowance.
        before=self._requests
        try:
            raw,_=self._request('GET',self._qr['poll'],timeout=5)
        except PilotError as error:
            if error.code=='provider_unavailable':
                self._requests=before
                return {'status':'waiting'}
            raise
        body=json_object(raw)
        if body.get('code')!=0 or not body.get('userId'):
            self._requests=before
            return {'status':'waiting'}
        uid=str(body['userId']);token=body.get('passToken')
        if not uid.isdecimal() or not isinstance(token,str) or not 8<=len(token)<=2048:
            raise PilotError('authorization_required')
        self._credentials=(uid,token)
        self._qr=None
        return {'status':'authorized','account_suffix':uid[-4:]}

    def _login_health(self):
        if not self._credentials:raise PilotError('authorization_required')
        uid,token=self._credentials
        if any(c in token for c in '\r\n;'):raise PilotError('invalid_input')
        raw,_=self._request('GET','https://account.xiaomi.com/pass/serviceLogin',
            params={'_json':'true','sid':'miothealth'},headers={'Cookie':f'userId={uid}; passToken={token}'})
        data=json_object(raw)
        try:
            if str(data['userId'])!=uid:raise PilotError('account_mismatch')
            security=base64.b64decode(data['ssecurity'],validate=True)
            if not 16<=len(security)<=64:raise PilotError('unsupported_response')
            location=validate_url(data['location'])
        except (KeyError,TypeError,ValueError):raise PilotError('authorization_required') from None
        # Never send the account-level token to the health landing domain.
        self._client.cookies.clear()
        _,headers=self._request('GET',location)
        from http.cookies import SimpleCookie
        collected=[]
        for header in headers.get_list('set-cookie'):
            cookie=SimpleCookie();cookie.load(header)
            for name,morsel in cookie.items():
                if name in {'serviceToken','userId','cUserId','yetAnotherServiceToken'}:
                    collected.append(name+'='+morsel.value)
        if not any(x.startswith('serviceToken=') for x in collected):
            raise PilotError('authorization_required')
        self._security=security;self._cookies='; '.join(collected)
        self._client.cookies.clear()

    def _read(self, region, payload):
        if region not in REGIONS or payload.get('key')!='sleep':raise PilotError('invalid_input')
        nonce=secrets.token_bytes(8)+struct.pack('>I',int(time.time()//60))
        key=hashlib.sha256(self._security+nonce).digest()
        form={'data':json.dumps(payload,separators=(',',':'))}
        form['rc4_hash__']=signature(READ_PATH,form,key)
        encrypted={name:base64.b64encode(rc4_drop1024(key,value.encode())).decode() for name,value in form.items()}
        encrypted['signature']=signature(READ_PATH,encrypted,key)
        encrypted['_nonce']=base64.b64encode(nonce).decode()
        host='hlth.io.mi.com' if region=='cn' else region+'.hlth.io.mi.com'
        raw,_=self._request('POST','https://'+host+READ_PATH,
            headers={'Cookie':self._cookies},data=encrypted)
        try:body=json_object(rc4_drop1024(key,base64.b64decode(raw,validate=True)))
        except (ValueError,TypeError):raise PilotError('unsupported_response') from None
        if body.get('code') in (401,403,-6,-10001):raise PilotError('authorization_required')
        if body.get('code')!=0 or not isinstance(body.get('result'),dict):
            raise PilotError('unsupported_response')
        return body['result']

    def preview_sleep(self, now=None):
        now=now or datetime.now(timezone.utc)
        if now.tzinfo is None:raise PilotError('invalid_input')
        start=now-timedelta(days=7)
        try:
            self._login_health()
            probes=[]
            for region in REGIONS:
                records=[];cursor=None;seen=set();truncated=False
                try:
                    for page in range(2):
                        payload={'key':'sleep','start_time':int(start.timestamp()),'end_time':int(now.timestamp())}
                        if cursor:payload['next_key']=cursor
                        result=self._read(region,payload)
                        batch=result.get('data_list',[])
                        if not isinstance(batch,list) or len(batch)>1000 or any(not isinstance(r,dict) for r in batch):
                            raise PilotError('unsupported_response')
                        records.extend(batch)
                        if not result.get('has_more'):break
                        cursor=result.get('next_key')
                        if not isinstance(cursor,(str,int)) or isinstance(cursor,bool) or str(cursor) in seen:
                            raise PilotError('unsupported_response')
                        seen.add(str(cursor));truncated=True
                    else:truncated=True
                    probes.append({'region':region,'status':'records_found' if records else 'no_records'})
                    if records:
                        return {'format':1,'source':'xiaomi_cloud_pilot','app_country':'PK',
                            'region':region,'window_start':start.isoformat(),'window_end':now.isoformat(),
                            'truncated':bool(result.get('has_more')),'probes':probes,'raw_records':records,
                            'preview':summarize_sleep(records),'canonical_imported':False}
                except PilotError as error:
                    # Health login already verified the account. A particular
                    # regional endpoint denying access does not identify the
                    # correct region, and does not justify a refresh/retry loop.
                    if error.code in {'rate_limited','request_limit','response_limit'}:raise
                    probes.append({'region':region,'status':error.code})
            return {'format':1,'source':'xiaomi_cloud_pilot','app_country':'PK',
                'window_start':start.isoformat(),'window_end':now.isoformat(),
                'probes':probes,'raw_records':[],'preview':[],'canonical_imported':False}
        finally:
            # One-use permission: no refresh loop or saved credential cache.
            self._credentials=None;self._security=b'';self._cookies='';self._qr=None
            self._client.cookies.clear()


def summarize_sleep(records):
    """Uninterpreted fields for comparison; never fabricate stages, zeroes or dates."""
    result=[];seen=set()
    for record in records:
        identity=hashlib.sha256(json.dumps(record,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        if identity in seen:continue
        seen.add(identity)
        raw=record.get('value',{})
        try:data=json.loads(raw) if isinstance(raw,str) else raw
        except (ValueError,RecursionError):data={}
        if not isinstance(data,dict):data={}
        def number(*names):
            for name in names:
                value=data.get(name)
                if isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value):return value
            return None
        start=number('bedtime','device_bedtime','bed_timestamp')
        end=number('wake_up_time','device_wake_up_time','out_bed_timestamp')
        valid=bool(start is not None and end is not None and 0<end-start<=48*3600 and 946684800<=start<=4102444800)
        stages=data.get('items')
        codes=sorted({str(s.get('state'))[:20] for s in stages if isinstance(s,dict)}) if isinstance(stages,list) else []
        result.append({'record_id':identity[:16],
            'start_utc':datetime.fromtimestamp(start,timezone.utc).isoformat() if valid else None,
            'end_utc':datetime.fromtimestamp(end,timezone.utc).isoformat() if valid else None,
            'elapsed_minutes':(end-start)/60 if valid else None,
            'reported_duration_raw':number('duration','total_duration'),
            'reported_score_raw':number('sleep_score','score'),
            'deep_raw':number('sleep_deep_duration'),'light_raw':number('sleep_light_duration'),
            'rem_raw':number('sleep_rem_duration'),'awake_raw':number('sleep_awake_duration','awake_duration'),
            'stage_codes':codes,'stage_labels_verified':False,
            'is_nap_raw':data.get('is_nap') if isinstance(data.get('is_nap'),bool) else None,
            'verification_required':True})
    return result
