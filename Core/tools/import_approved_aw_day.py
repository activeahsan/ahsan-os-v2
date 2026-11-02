"""One explicit owner-approved minimized local day import; no automatic backfill."""
import argparse,hashlib,importlib.util,json,os,socket,time
from datetime import datetime,timedelta,time as day_time,timezone,date
from pathlib import Path
from zoneinfo import ZoneInfo

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--approved-date',required=True);args=ap.parse_args()
    day=date.fromisoformat(args.approved_date)
    if day!=date(2026,10,20):raise ValueError('Only the explicitly approved October 20 import is authorized')
    root=Path(__file__).resolve().parents[1]
    spec=importlib.util.spec_from_file_location('bridge',root/'integrations/activitywatch/bridge.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    c=m.config()
    if c['windows_user']!=m.getpass.getuser() or not m.owner_verified():raise ValueError('Same-user ActivityWatch required')
    cfg=m.request(m.API,'/v1/digital-activity/config',c['token']);p=cfg['policy']
    if cfg['state']!='active':raise ValueError('Collector not active')
    start=datetime.combine(day,day_time.min,ZoneInfo('Asia/Karachi')).astimezone(timezone.utc)
    end=min(m.collection_start(m.stamp(c['paired_at'])),start+timedelta(days=1),m.floor(datetime.now(timezone.utc)-timedelta(minutes=10)))
    info=m.request(m.AW,'/api/0/info');b=m.request(m.AW,'/api/0/buckets/');host=info['hostname']
    windows=[k for k,v in b.items() if k.startswith('aw-watcher-window_') and v.get('hostname')==host]
    afks=[k for k,v in b.items() if k.startswith('aw-watcher-afk_') and v.get('hostname')==host]
    if len(windows)!=1 or len(afks)!=1:raise ValueError('Ambiguous watcher ownership')
    web=[k for k,v in b.items() if k.startswith('aw-watcher-web-') and v.get('hostname') in {host,'unknown'}]
    # Raw evidence is read locally once, never written or printed.
    w=m.events(windows[0],start,end);f=m.events(afks[0],start,end);sites=[r for k in web[:6] for r in m.events(k,start,end)]
    receipts=[];skipped=0;cursor=start;deadline=time.monotonic()+240
    while cursor+timedelta(minutes=5)<=end:
        if time.monotonic()>deadline:raise ValueError('Bounded import exceeded; no blind replay')
        until=cursor+timedelta(minutes=5)
        payload=m.aggregate(cursor,until,w,f,sites,p)
        if all(r['state'] in {'unknown','unavailable'} for r in payload['segments']):skipped+=1;cursor=until;continue
        payload['acquisition']='owner_approved_import'
        fingerprint=hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        prior=m.request(m.API,'/v1/digital-activity/receipt?start='+str(int(cursor.timestamp()))+'&fingerprint='+fingerprint,c['token'])
        if prior['state']=='conflict':raise ValueError('Original interval differs; preserved, review required')
        result=prior if prior['state']=='already_stored' else m.request(m.API,'/v1/digital-activity/ingest',c['token'],payload)
        if result['state'] not in {'stored_encrypted','already_stored'}:raise ValueError('Durable receipt missing')
        check=m.request(m.API,'/v1/digital-activity/receipt?start='+str(int(cursor.timestamp()))+'&fingerprint='+fingerprint,c['token'])
        if check['state']!='already_stored':raise ValueError('Readback receipt failed')
        receipts.append({'start':m.iso(cursor),'fingerprint':fingerprint,'state':result['state']});cursor=until
    report={'approved_date':str(day),'from':m.iso(start),'through':m.iso(end),'intervals_verified':len(receipts),'no_source_intervals_skipped':skipped,'raw_urls_titles_uploaded':False,'new_xp':0,'live_cursor_changed':False,'receipts':receipts}
    folder=root/'data/monitoring';folder.mkdir(exist_ok=True)
    (folder/'os012-approved-import-20261020.json').write_text(json.dumps(report,indent=2))
    print(json.dumps({k:v for k,v in report.items() if k!='receipts'}))

if __name__=='__main__':
    try:main()
    except Exception as e:print(json.dumps({'import_incomplete':True,'category':type(e).__name__,'no_conflicting_records_overwritten':True}));raise SystemExit(1)
