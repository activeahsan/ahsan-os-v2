"""Read existing encrypted cloud backup; no production writes or scope expansion.

Reuses the application's already-granted Drive credentials in memory. Outputs
only encrypted source material and safe counts. Never prints tokens or domains.
"""
import json,hashlib,os,socket
from pathlib import Path
from ahsan_os.crypto import decrypt_secret,read_key,encrypt_secret
from ahsan_os.services.cloud_backup import unpack,decode
from ahsan_os.services.stream_backup import frames
from tools.backup_cloud_snapshot import ROOT

AREA=ROOT/'data/monitoring/digital-domain-audit-20261023'

def capture():
    socket.setdefaulttimeout(30)
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaIoBaseDownload
    key=read_key(ROOT/'data/keys/backup_encryption.key')
    config=json.loads(decrypt_secret((ROOT.parent/'Backups/cloud-snapshots/pre-contract4-config-20261023T033743Z.bin').read_bytes(),key))['api']
    backup=ROOT.parent/'Backups/cloud-snapshots/pre-live-recovery-20261019T155407Z.aosvaultbak'
    tables=unpack(backup.read_bytes(),key)['tables']
    credential=next({k:decode(v) for k,v in r.items()} for r in tables['integration_credentials'] if decode(r['integration'])=='google')
    info=json.loads(decrypt_secret(credential['ciphertext'],config['GOOGLE_TOKEN_ENCRYPTION_KEY']))
    credentials=Credentials.from_authorized_user_info(info)
    service=build('drive','v3',credentials=credentials,cache_discovery=False)
    del tables,info,credential
    name='ahsanos-cloud-2026-10-23-daily.aosvaultbak'
    rows=service.files().list(q="name = '"+name+"' and trashed = false",fields='files(id,name,size,md5Checksum,createdTime)',pageSize=10).execute()['files']
    if len(rows)!=1:raise ValueError('Unique existing October 23 encrypted backup unavailable')
    meta=rows[0];AREA.mkdir(parents=True,exist_ok=True);target=AREA/'source-backup-http.aosvaultbak'
    if not target.exists() or target.stat().st_size<int(meta['size']):
        import httpx
        from concurrent.futures import ThreadPoolExecutor
        size=int(meta['size']);offset=target.stat().st_size if target.exists() else 0
        if size>1024*1024*1024:raise ValueError('Encrypted snapshot exceeds bound')
        width=(size-offset+2)//3
        ranges=[(a,min(size-1,a+width-1)) for a in range(offset,size,width)]
        def fetch(bounds):
            a,b=bounds;part=AREA/('source-range-'+str(a)+'.bin')
            if part.exists() and part.stat().st_size==b-a+1:return part
            if part.exists():raise ValueError('Partial range retained; inspect rather than overwrite')
            with part.open('xb') as out,httpx.Client(timeout=httpx.Timeout(30,connect=15)) as client:
                with client.stream('GET','https://www.googleapis.com/drive/v3/files/'+meta['id'],params={'alt':'media'},headers={'Authorization':'Bearer '+credentials.token,'Range':f'bytes={a}-{b}'}) as response:
                    response.raise_for_status()
                    if response.status_code!=206 or response.headers.get('Content-Range')!=f'bytes {a}-{b}/{size}':raise ValueError('Authenticated byte-range mismatch')
                    for chunk in response.iter_bytes(1024*1024):out.write(chunk)
            if part.stat().st_size!=b-a+1:raise ValueError('Incomplete encrypted range')
            return part
        with ThreadPoolExecutor(max_workers=3) as pool:parts=list(pool.map(fetch,ranges))
        with target.open('ab') as out:
            for part in parts:
                with part.open('rb') as stream:
                    for chunk in iter(lambda:stream.read(1024*1024),b''):out.write(chunk)
    md5=hashlib.md5()
    with target.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):md5.update(chunk)
    if md5.hexdigest()!=meta['md5Checksum']:raise ValueError('Backup transport checksum mismatch')
    selected=[];table=None;backup_key=config['CLOUD_BACKUP_ENCRYPTION_KEY'];owner=config.get('USER_ID','ahsan')
    for frame in frames(target,backup_key):
        if frame['kind']=='table':table=frame['name']
        elif frame['kind']=='row' and table in {'coach_actions','profiles'}:
            r={k:decode(v) for k,v in frame['value'].items()}
            if r.get('user_id')!=owner:continue
            if table=='profiles':
                selected.append({'table':table,'row':{'user_id':r['user_id'],'operational_timezone':r['operational_timezone'],
                    'profile_data':{'digital_policy':r['profile_data'].get('digital_policy')}}})
            elif r['action_type']=='digital_device' or r['action_type']=='digital_batch' and r['proposal']['end']>'2026-10-19T19:00:00+00:00' and r['proposal']['start']<'2026-10-22T19:00:00+00:00':
                selected.append({'table':table,'row':{k:r[k] for k in ('action_id','user_id','action_type','status','idempotency_key','proposal')},'created_at':r['created_at'].isoformat()})
    # The inner frame iterator verifies the complete encrypted archive footer.
    # Freeze the current approved policy through the existing authenticated read;
    # the historical backup may predate that policy. Never post a policy change.
    import httpx
    from ahsan_os.settings import Settings
    from ahsan_os.services import digital_activity as digital
    s=Settings(_env_file=None,environment='test',database_url='sqlite+pysqlite:///:memory:',user_id=owner,
        core_service_secret=config['CORE_SERVICE_SECRET'],conversation_encryption_key=config.get('CONVERSATION_ENCRYPTION_KEY',''),
        conversation_encryption_key_id=config.get('CONVERSATION_ENCRYPTION_KEY_ID','v2'),
        conversation_legacy_keys=json.loads(config.get('CONVERSATION_LEGACY_KEYS','{}')),
        conversation_legacy_service_secrets=json.loads(config.get('CONVERSATION_LEGACY_SERVICE_SECRETS','[]')))
    with httpx.Client(timeout=30) as client:
        response=client.post('https://api-production-c68a.up.railway.app/v1/chatgpt/read',
            headers={'Authorization':'Bearer '+s.core_service_secret},json={'name':'digital_activity','arguments':{'date_from':'2026-10-20','date_to':'2026-10-22'}})
        response.raise_for_status();live=response.json()
    if live['query_truncated']:raise ValueError('Existing live comparison is truncated; cannot establish snapshot parity')
    if live['policy']['revision']!=1 or len(live['policy']['rules'])!=36 or len(live['policy']['categories'])!=13:raise ValueError('Owner-approved policy changed; review before analyzing')
    for record in selected:
        if record['table']=='profiles':record['row']['profile_data']['digital_policy']=digital.pack(live['policy'],s)
    payload={'snapshot_created_at':meta['createdTime'],'records':selected,
        'live_comparison':{k:live[k] for k in ('policy','devices','daily','query_truncated')}}
    result=AREA/'domain-evidence.bin'
    if result.exists():raise ValueError('Retain the existing encrypted extraction; do not overwrite')
    result.write_bytes(encrypt_secret(json.dumps(payload,default=str).encode(),key))
    return {'encrypted_snapshot':str(result),'digital_batches':sum(v['row'].get('action_type')=='digital_batch' for v in selected),'raw_urls_or_titles_exported':False,'production_writes':0}


if __name__=='__main__':
    try:print(json.dumps(capture()))
    except Exception as e:print(json.dumps({'capture_failed':True,'category':type(e).__name__}));raise SystemExit(1) from None
