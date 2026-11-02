"""Local-only analysis of retained encrypted evidence; existing API is read-only.

Detailed inventories remain encrypted. Console output is aggregate evidence only,
except adult domains explicitly requested by the owner. No new collection.
"""
import json
from datetime import datetime
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from ahsan_os.crypto import decrypt_secret,read_key,encrypt_secret
from ahsan_os.database import Base
from ahsan_os import models,vault_models
from ahsan_os.models import CoachAction,Profile
from ahsan_os.settings import Settings
from ahsan_os.services import digital_activity as d,digital_domain_audit as audit
from tools.backup_cloud_snapshot import ROOT
from tools.digital_domain_snapshot import AREA

def run():
    import httpx
    key=read_key(ROOT/'data/keys/backup_encryption.key')
    config=json.loads(decrypt_secret((ROOT.parent/'Backups/cloud-snapshots/pre-contract4-config-20261023T033743Z.bin').read_bytes(),key))['api']
    snapshot=json.loads(decrypt_secret((AREA/'domain-evidence.bin').read_bytes(),key))
    s=Settings(_env_file=None,environment='test',database_url='sqlite+pysqlite:///:memory:',user_id=config.get('USER_ID','ahsan'),
        core_service_secret=config['CORE_SERVICE_SECRET'],conversation_encryption_key=config.get('CONVERSATION_ENCRYPTION_KEY',''),
        conversation_encryption_key_id=config.get('CONVERSATION_ENCRYPTION_KEY_ID','v2'),
        conversation_legacy_keys=json.loads(config.get('CONVERSATION_LEGACY_KEYS','{}')),
        conversation_legacy_service_secrets=json.loads(config.get('CONVERSATION_LEGACY_SERVICE_SECRETS','[]')))
    with httpx.Client(timeout=30) as client:
        response=client.post('https://api-production-c68a.up.railway.app/v1/chatgpt/read',headers={'Authorization':'Bearer '+s.core_service_secret},
            json={'name':'digital_activity','arguments':{'date_from':'2026-10-20','date_to':'2026-10-22'}})
        response.raise_for_status();live=response.json()
    assert not live['query_truncated'] and live['policy']['revision']==1 and len(live['policy']['rules'])==36 and len(live['policy']['categories'])==13
    engine=create_engine('sqlite+pysqlite:///:memory:');Base.metadata.create_all(engine)
    with Session(engine) as db:
        for v in snapshot['records']:
            r=v['row']
            if v['table']=='profiles':
                r={**r,'profile_data':{'digital_policy':d.pack(live['policy'],s)}};db.add(Profile(**r))
            else:
                r={**r,'created_at':datetime.fromisoformat(v['created_at'])}
                if r['action_type']=='digital_device':
                    current=next((x for x in live['devices'] if x['device_id']==r['action_id']),None)
                    if current:r={**r,'status':current['state'],'proposal':{**r['proposal'],**{k:current[k] for k in ('revision','last_seen_at','last_upload_at','last_interval_end','collector_state','buffered','browser_available') if k in current}}}
                db.add(CoachAction(**r))
        db.commit()
        args={'date_from':'2026-10-20','date_to':'2026-10-22','policy_revision':1,'limit':200}
        all_rows=[];cursor=None
        while True:
            result=audit.read(db,s,{**args,**({'cursor':cursor} if cursor else {})})
            all_rows.extend(result['domains']);cursor=result['next_cursor']
            if not cursor:break
        by_day={(v['device_id'],v['on']):v['states_microseconds'] for v in result['coverage']['daily']}
        parity=[]
        for day in live['daily']:
            actual=by_day.get((day['device_id'],day['on']),{})
            parity.append(all(abs(actual.get(k,0)-round(day[k]*1000000))<=2 for k in d.STATES))
        if not all(parity):raise ValueError('Historical snapshot and live retained daily states differ; do not claim complete current inventory')
        p=live['policy'];adult=[r for r in all_rows if 'Adult Content' in r['categories']]
        before={}
        for record in snapshot['records']:
            r=record['row']
            if r.get('action_type')!='digital_batch':continue
            for seg in d.unpack(r['proposal']['ciphertext'],s)['segments']:
                if any(seg['domain']==v['domain'] for v in adult) and seg['state'] in {'active','input_idle','passive_media'}:
                    old=next((rule['category'] for rule in p['rules'] if (not rule['app'] or seg['app'].lower()==rule['app'].lower()) and (not rule['domain'] or d.domain_matches(seg['domain'],rule['domain']))),'Other / Unclassified')
                    before.setdefault(seg['domain'],set()).add(old)
        output={**result,'domains':all_rows,'next_cursor':None,'snapshot_created_at':snapshot['snapshot_created_at'],
            'snapshot_date':snapshot.get('snapshot_date'),'source_verification':snapshot.get('source_verification'),
            'comparison':{'live_daily_state_parity':all(parity),'live_query_truncated':False,'policy_rules':36,'policy_categories':13,
                'old_category_labels_for_adult_domains':{k:sorted(v) for k,v in before.items()}},
            'note':'Snapshot evidence matches current live daily measured states; local new reader, not a deployed connector call.'}
        target=AREA/'complete-domain-inventory-v3.bin'
        if target.exists():raise ValueError('Keep existing encrypted result; do not overwrite')
        target.write_bytes(encrypt_secret(json.dumps(output,default=str).encode(),key))
        summary={'source_snapshot_at':snapshot['snapshot_created_at'],'source_snapshot_date':snapshot.get('snapshot_date'),'live_daily_state_parity':all(parity),
            'retained_batches':result['coverage']['retained_batches'],'retained_segments':result['coverage']['retained_segments'],
            'domains':len(all_rows),'total_seconds':result['total_matching_seconds'],
            'adult_domains':adult,'adult_total_seconds':audit.seconds(sum(r['measured_microseconds'] for r in adult)),
            'adult_recorded_tag_total_seconds':audit.seconds(sum(r['recorded_tag_microseconds'] for r in adult)),
            'all_recorded_tag_seconds':result['total_recorded_tag_seconds'],
            'before_labels':{k:sorted(v) for k,v in before.items()},'coverage_daily':result['coverage']['daily'],
            'encrypted_inventory':str(target),'policy_unchanged':True,'production_writes':0}
    engine.dispose();return summary

if __name__=='__main__':
    try:print(json.dumps(run(),default=str))
    except Exception as e:print(json.dumps({'analysis_failed':True,'category':type(e).__name__}));raise SystemExit(1) from None
