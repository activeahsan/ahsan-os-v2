"""Ahsan OS Windows ActivityWatch bridge. Stdlib only; no key/screen capture.

Raw ActivityWatch events exist only in memory and ActivityWatch's own local DB.
Outbox and credentials are Windows DPAPI/current-user encrypted. No Core key.
"""
import argparse,ctypes,getpass,hashlib,json,os,re,socket,sqlite3,subprocess,sys,time,uuid
from datetime import datetime,timedelta,timezone
from pathlib import Path
from urllib.request import Request,urlopen,build_opener,ProxyHandler
from urllib.error import HTTPError
from urllib.parse import urlparse

VERSION='1' # Wire protocol version; keep compatible with the deployed heartbeat.
IMPLEMENTATION='domain-attribution-20261023'
API='https://api-production-c68a.up.railway.app'
AW='http://127.0.0.1:5600'
HOME=Path(os.environ.get('LOCALAPPDATA',str(Path.home())))/'AhsanOSDigitalBridge'
BROWSERS={'chrome':'chrome','msedge':'edge','firefox':'firefox','brave':'brave','opera':'opera','vivaldi':'vivaldi'}

def stamp(v):
    d=datetime.fromisoformat(v.replace('Z','+00:00'))
    if d.tzinfo is None:raise ValueError('Source timestamps need offsets')
    return d.astimezone(timezone.utc)
def iso(d):return d.astimezone(timezone.utc).isoformat()
def floor(d):return datetime.fromtimestamp(int(d.timestamp())//300*300,timezone.utc)
def collection_start(paired_at):
    """First complete source window at/after pairing; never import earlier evidence."""
    boundary=floor(paired_at)
    return boundary if boundary==paired_at else boundary+timedelta(minutes=5)
def clean_domain(url):
    try:
        u=urlparse(url)
        if u.scheme not in {'http','https'} or u.username or u.password:return ''
        host=(u.hostname or '').encode('idna').decode().lower().rstrip('.')
        return host if re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}',host) else ''
    except (ValueError,UnicodeError):return ''
def clean_app(app):
    app=app.replace('\\','/').rsplit('/',1)[-1]
    return app if re.fullmatch(r'[\w .+()@-]{1,96}\.exe',app,re.I) else ''
def domain_matches(d,r):return bool(r) and (d==r or d.endswith('.'+r))
def minimize(batch,p):
    batch=json.loads(json.dumps(batch));batch['policy_revision']=p['revision']
    for seg in batch['segments']:
        if seg['app'].lower() in [a.lower() for a in p['exclude_apps']] or any(domain_matches(seg['domain'],d) for d in p['exclude_domains']):
            seg.update(app='',domain='',state='excluded',changes=0)
        if not p['share_domains']:seg['domain']=''
    return batch

def aggregate(start,end,windows,afk,web,policy,*,unavailable=False,system_signals=()):
    """Disjoint intersection, never sum overlapping watchers. Input idle != absence."""
    def clipped(rows):
        out=[]
        for r in rows:
            a=max(start,stamp(r['timestamp']));b=min(end,stamp(r['timestamp'])+timedelta(seconds=max(0,float(r['duration']))))
            if a<b:out.append((a,b,r))
        return out
    ws,afs,bs,ss=map(clipped,(windows,afk,web,system_signals))
    points=sorted({start,end,*[x for collection in (ws,afs,bs,ss) for a,b,r in collection for x in (a,b)]})
    def at(rows,x):
        matches=[(a,r) for a,b,r in rows if a<=x<b]
        return max(matches,key=lambda v:v[0])[1] if matches else None
    segments=[];last_window=None
    for a,b in zip(points,points[1:]):
        w,f,signal=at(ws,a),at(afs,a),at(ss,a)
        app=clean_app((w or {}).get('data',{}).get('app',''));domain=''
        data=(w or {}).get('data',{});browser=next((v for k,v in BROWSERS.items() if k in app.lower()),None)
        candidates=[r for x,y,r in bs if browser and x<=a<y and (browser in r.get('_bucket','').lower() or (browser=='edge' and 'chrome' in r.get('_bucket','').lower()))]
        site=candidates[-1] if len(candidates)==1 else None
        private=bool(browser and (not site or site.get('data',{}).get('incognito') is not False))
        private=private or bool(re.search(r'incognito|inprivate|private browsing',str(data.get('title','')),re.I))
        if unavailable:state='unavailable'
        elif app.lower()=='lockapp.exe' or signal and signal['data'].get('state')=='locked':state='locked'
        elif private:state='excluded'
        elif not w or not f:state='unknown'
        elif f['data'].get('status')=='not-afk':state='active'
        elif f['data'].get('status')=='afk':state='passive_media' if site and site['data'].get('audible') is True else 'input_idle'
        else:state='unknown'
        if site and not private:domain=clean_domain(site['data'].get('url',''))
        if state in {'unknown','excluded','unavailable','locked'}:app=domain=''
        wid=(w or {}).get('id');changes=int(wid is not None and wid!=last_window);last_window=wid
        item={'start':iso(a),'end':iso(b),'state':state,'app':app,'domain':domain,'changes':changes}
        # Title changes on the same executable become counts, never text.
        if segments and all(segments[-1][k]==item[k] for k in ('state','app','domain')):
            segments[-1]['end']=item['end'];segments[-1]['changes']+=changes
        else:segments.append(item)
    result={'start':iso(start),'end':iso(end),'policy_revision':policy['revision'],'segments':segments,
        'source':'activitywatch','bridge_version':VERSION,'browser_available':bool(bs)}
    return minimize(result,policy)

class Blob(ctypes.Structure):
    _fields_=[('cbData',ctypes.c_ulong),('pbData',ctypes.POINTER(ctypes.c_ubyte))]
def dpapi(raw,decode=False):
    if os.name!='nt':raise RuntimeError('Windows current-user DPAPI required')
    crypt=ctypes.WinDLL('crypt32',use_last_error=True);kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    buf=ctypes.create_string_buffer(raw);src=Blob(len(raw),ctypes.cast(buf,ctypes.POINTER(ctypes.c_ubyte)));dst=Blob()
    fn=crypt.CryptUnprotectData if decode else crypt.CryptProtectData
    fn.argtypes=[ctypes.POINTER(Blob),ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_ulong,ctypes.POINTER(Blob)]
    fn.restype=ctypes.c_bool
    if not fn(ctypes.byref(src),None,None,None,None,1,ctypes.byref(dst)):raise ctypes.WinError(ctypes.get_last_error())
    try:return ctypes.string_at(dst.pbData,dst.cbData)
    finally:
        kernel.LocalFree.argtypes=[ctypes.c_void_p];kernel.LocalFree(dst.pbData)
def save_config(p):
    HOME.mkdir(parents=True,exist_ok=True)
    tmp=HOME/'config.tmp';tmp.write_bytes(dpapi(json.dumps(p).encode()));os.replace(tmp,HOME/'config.dpapi')
def config():return json.loads(dpapi((HOME/'config.dpapi').read_bytes(),True))
def request(base,path,token=None,data=None):
    if base not in {API,AW}:raise ValueError('Unapproved endpoint')
    headers={'Content-Type':'application/json'}
    if token:headers['Authorization']='Bearer '+token
    req=Request(base+path,headers=headers,data=None if data is None else json.dumps(data).encode())
    opener=build_opener(ProxyHandler({})) if base==AW else build_opener()
    with opener.open(req,timeout=15) as r:
        raw=r.read(2*1024*1024+1)
        if len(raw)>2*1024*1024:raise ValueError('Bound exceeded')
        return json.loads(raw)
def owner_verified():
    """Fail closed if the listening ActivityWatch process belongs to another user."""
    command="$c=Get-NetTCPConnection -State Listen -LocalPort 5600 -ErrorAction Stop | Select-Object -First 1; if($c.LocalAddress -notin @('127.0.0.1','::1')){exit 2}; $p=Get-CimInstance Win32_Process -Filter ('ProcessId='+$c.OwningProcess); $sid=(Invoke-CimMethod -InputObject $p -MethodName GetOwnerSid).Sid; if($sid -eq [Security.Principal.WindowsIdentity]::GetCurrent().User.Value){'OWNED'}"
    ps=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    r=subprocess.run([str(ps),'-NoProfile','-NonInteractive','-Command',command],capture_output=True,timeout=20,
        creationflags=0x08000000)
    return r.returncode==0 and r.stdout.decode(errors='ignore').strip()=='OWNED'
def locked():
    user=ctypes.WinDLL('user32',use_last_error=True)
    user.OpenInputDesktop.argtypes=[ctypes.c_ulong,ctypes.c_bool,ctypes.c_ulong];user.OpenInputDesktop.restype=ctypes.c_void_p
    h=user.OpenInputDesktop(0,False,0x0100)
    if not h:return True
    try:
        user.SwitchDesktop.argtypes=[ctypes.c_void_p];return not bool(user.SwitchDesktop(h))
    finally:user.CloseDesktop.argtypes=[ctypes.c_void_p];user.CloseDesktop(h)
def events(bucket,start,end):
    # Query API's timeperiod includes intersections of long-running heartbeats.
    result=request(AW,'/api/0/query/',data={'timeperiods':[iso(start)+'/'+iso(end)],
        'query':['events = query_bucket('+json.dumps(bucket)+');','RETURN = events;']})
    rows=result[0]
    if not isinstance(rows,list) or len(rows)>10000:raise ValueError('Watcher period too large')
    return [{**r,'_bucket':bucket} for r in rows]
def snapshot(start,end,p,signals):
    if not owner_verified():return aggregate(start,end,[],[],[],p,unavailable=True)
    info=request(AW,'/api/0/info');buckets=request(AW,'/api/0/buckets/')
    host=info.get('hostname');windows=[k for k,v in buckets.items() if k.startswith('aw-watcher-window_') and v.get('hostname')==host]
    afks=[k for k,v in buckets.items() if k.startswith('aw-watcher-afk_') and v.get('hostname')==host]
    if len(windows)!=1 or len(afks)!=1:return aggregate(start,end,[],[],[],p,unavailable=True)
    browsers=[k for k,v in buckets.items() if k.startswith('aw-watcher-web-') and v.get('hostname') in {host,'unknown'}]
    web=[r for k in browsers[:6] for r in events(k,start,end)]
    return aggregate(start,end,events(windows[0],start,end),events(afks[0],start,end),web,p,system_signals=signals)
def db():
    conn=sqlite3.connect(HOME/'buffer.sqlite');conn.execute('CREATE TABLE IF NOT EXISTS pending (start INTEGER PRIMARY KEY,payload BLOB NOT NULL)')
    conn.execute('CREATE TABLE IF NOT EXISTS signals (start INTEGER PRIMARY KEY,end INTEGER,locked INTEGER)');return conn
def tick():
    c=config()
    if c['windows_user']!=getpass.getuser():raise RuntimeError('Different Windows user')
    now=datetime.now(timezone.utc);online=True
    try:
        current=request(API,'/v1/digital-activity/config',c['token'])
        c['cached_config']=current;c['policy_seen']=now.timestamp()
    except HTTPError as e:
        if e.code in {401,403}:raise RuntimeError('Collector credential revoked/disabled') from None
        online=False;current=c.get('cached_config')
    except OSError:online=False;current=c.get('cached_config')
    if not current or now.timestamp()-c.get('policy_seen',0)>86400:raise RuntimeError('Refresh authorization before more collection')
    p=current['policy']
    pause=(HOME/'PAUSED').exists() or current['state']!='active'
    with db() as conn:
        # Record only bounded continuity; a long sleep/offline gap is unknown.
        last=c.get('last_tick')
        if last and now.timestamp()-last<=90:
            conn.execute('INSERT OR REPLACE INTO signals VALUES (?,?,?)',(int(last),int(now.timestamp()),int(locked())))
        c['last_tick']=now.timestamp()
        if online:
            request(API,'/v1/digital-activity/heartbeat',c['token'],{'state':'paused' if pause else 'running',
                'buffered':conn.execute('SELECT count(*) FROM pending').fetchone()[0],'bridge_version':VERSION})
        sync=current.get('sync_request') if online else None
        if pause:
            c['cursor']=iso(floor(now));save_config(c)
            if sync and sync['state']=='requested':request(API,'/v1/digital-activity/sync-result',c['token'],{'request_id':sync['request_id'],'state':'paused'})
            return
        cursor=max(stamp(c['cursor']),collection_start(stamp(c['paired_at'])));cutoff=floor(now-timedelta(minutes=10))
        # Outbox bounded by both age and count; never silently delete unsent data.
        if conn.execute('SELECT count(*) FROM pending').fetchone()[0]>=8640:raise RuntimeError('Outbox full; inspect connection')
        for _ in range(12):
            if cursor+timedelta(minutes=5)>cutoff:break
            end=cursor+timedelta(minutes=5)
            signals=[{'timestamp':iso(datetime.fromtimestamp(a,timezone.utc)),'duration':b-a,'data':{'state':'locked' if l else 'unlocked'}}
                for a,b,l in conn.execute('SELECT start,end,locked FROM signals WHERE end>? AND start<?',(cursor.timestamp(),end.timestamp()))]
            try:payload=snapshot(cursor,end,p,signals)
            except (OSError,ValueError,HTTPError):payload=aggregate(cursor,end,[],[],[],p,unavailable=True)
            conn.execute('INSERT OR IGNORE INTO pending VALUES (?,?)',(int(cursor.timestamp()),dpapi(json.dumps(payload).encode())))
            conn.commit();cursor=end;c['cursor']=iso(cursor);save_config(c)
        for start,encrypted in conn.execute('SELECT start,payload FROM pending ORDER BY start LIMIT 12').fetchall():
            if not online:break
            old=json.loads(dpapi(encrypted,True))
            digest=hashlib.sha256(json.dumps(old,sort_keys=True,separators=(',',':')).encode()).hexdigest()
            prior=request(API,'/v1/digital-activity/receipt?start='+str(start)+'&fingerprint='+digest,c['token'])
            if prior['state']=='already_stored':
                conn.execute('DELETE FROM pending WHERE start=?',(start,));conn.commit();continue
            if prior['state']=='conflict':raise RuntimeError('Interval conflict; retained for review')
            data=minimize(old,p)
            # DPAPI stores the final payload before transmission: retries are exact.
            conn.execute('UPDATE pending SET payload=? WHERE start=?',(dpapi(json.dumps(data).encode()),start));conn.commit()
            result=request(API,'/v1/digital-activity/ingest',c['token'],data)
            if result.get('state') not in {'stored_encrypted','already_stored'}:raise RuntimeError('No durable receipt')
            conn.execute('DELETE FROM pending WHERE start=?',(start,));conn.commit()
        conn.execute('DELETE FROM signals WHERE end<?',(int(now.timestamp())-32*86400,))
    save_config(c)
    if sync and sync['state']=='requested':
        # Receipt means finalized evidence uploaded, not live/instantaneous capture.
        remaining=stamp(c['cursor'])<cutoff
        request(API,'/v1/digital-activity/sync-result',c['token'],
            {'request_id':sync['request_id'],'state':'uploaded' if remaining else 'caught_up'})
def single_instance():
    k=ctypes.WinDLL('kernel32',use_last_error=True);k.CreateMutexW.argtypes=[ctypes.c_void_p,ctypes.c_bool,ctypes.c_wchar_p];k.CreateMutexW.restype=ctypes.c_void_p
    handle=k.CreateMutexW(None,False,'Local\\AhsanOSDigitalBridge-'+hashlib.sha256(getpass.getuser().encode()).hexdigest()[:16])
    if not handle or ctypes.get_last_error()==183:raise RuntimeError('Collector already running')
    return handle
def main():
    ap=argparse.ArgumentParser();ap.add_argument('command',choices=['pair','run','once','pause','resume','status','revoke','idle-threshold'])
    args=ap.parse_args();HOME.mkdir(parents=True,exist_ok=True)
    if args.command=='idle-threshold':print(config()['cached_config']['policy']['idle_threshold_seconds']);return
    if args.command=='pair':
        token=getpass.getpass('Paste collector pairing token (hidden): ').strip()
        d=request(API,'/v1/digital-activity/config',token)
        save_config({'token':token,'device_id':d['device_id'],'windows_user':getpass.getuser(),'cached_config':d,'policy_seen':time.time(),
            'cursor':iso(collection_start(datetime.now(timezone.utc))),'paired_at':iso(datetime.now(timezone.utc))})
        print('Paired. Collection starts from now, not historical browser data.');return
    if args.command=='pause':(HOME/'PAUSED').touch();print('Collector paused. ActivityWatch itself remains local.');return
    if args.command=='resume':(HOME/'PAUSED').unlink(missing_ok=True);print('Collector resumed.');return
    if args.command=='revoke':request(API,'/v1/digital-activity/revoke',config()['token'],{});return
    if args.command=='status':
        p=HOME/'status.json';print(p.read_text() if p.exists() else 'Not running yet');return
    mutex=single_instance()
    while not (HOME/'STOP').exists():
        try:tick();state='paused' if (HOME/'PAUSED').exists() else 'running'
        except Exception as e:state='needs_attention:'+type(e).__name__
        (HOME/'status.json').write_text(json.dumps({'at':iso(datetime.now(timezone.utc)),'state':state,'raw_titles_urls_uploaded':False}))
        if args.command=='once':break
        time.sleep(60)

if __name__=='__main__':main()
