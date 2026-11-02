"""Explicit rollout support. Never print credentials or private source rows."""
import argparse,json,os,subprocess,zlib
from pathlib import Path
from datetime import datetime,timezone
from sqlalchemy import create_engine
from ahsan_os.crypto import decrypt_secret,encrypt_secret,read_key,generate_symmetric_key
from tools.backup_cloud_snapshot import PROJECT,ENVIRONMENT,ROOT,MAGIC,decode


def cli(*args,input=None):
    result=subprocess.run([os.environ['AHSAN_RAILWAY_BIN'],*args],input=input,
        capture_output=True,text=True,timeout=60)
    if result.returncode:raise RuntimeError('Railway operation failed; inspect the named operation without exposing variables')
    return result.stdout


def variables(service):
    return json.loads(cli('variables','--project',PROJECT,'--environment',ENVIRONMENT,'--service',service,'--json'))


def capture_config():
    data={name:variables(name) for name in ('api','worker')}
    key=read_key(ROOT/'data/keys/backup_encryption.key')
    target=ROOT.parent/'Backups/cloud-snapshots'/('pre-contract4-config-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'.bin')
    target.parent.mkdir(parents=True,exist_ok=True)
    raw=json.dumps(data,sort_keys=True).encode()
    ciphertext=encrypt_secret(raw,key)
    assert decrypt_secret(ciphertext,key)==raw
    with target.open('xb') as output:output.write(ciphertext)
    protected=['DATABASE_URL','CORE_SERVICE_SECRET','GOOGLE_TOKEN_ENCRYPTION_KEY','CLOUD_VAULT_ENCRYPTION_KEY','CLOUD_VAULT_PRIVATE_KEY','CLOUD_BACKUP_ENCRYPTION_KEY']
    print(json.dumps({'configuration_backup_encrypted':True,'path':str(target),
        'shared_keys_match':{k:bool(data['api'].get(k)) and data['api'].get(k)==data['worker'].get(k) for k in protected},
        'history_key_already_independent':bool(data['api'].get('CONVERSATION_ENCRYPTION_KEY'))}))


def audit_backup(path,test_url):
    from sqlalchemy.engine import make_url
    from ahsan_os.services.cloud_backup import pack,encode,restore_postgres_isolated
    from ahsan_os import vault_models
    from ahsan_os.database import Base
    parsed=make_url(test_url)
    if parsed.host!='127.0.0.1' or parsed.database!='ahsan_repair_synthetic':raise ValueError('Isolated loopback database required')
    payload=Path(path).read_bytes()
    if not payload.startswith(MAGIC):raise ValueError('Unsupported backup')
    key=read_key(ROOT/'data/keys/backup_encryption.key')
    tables=json.loads(zlib.decompress(decrypt_secret(payload[len(MAGIC):],key)))['tables']
    decoded={name:[{k:decode(v) for k,v in row.items()} for row in rows] for name,rows in tables.items()}
    # The older SSH snapshot captured database insertion order; the independent
    # verifier compares primary-key order. Normalize ordering, not row contents.
    for name,rows in decoded.items():
        keys=[c.name for c in Base.metadata.tables[name].primary_key] if name in Base.metadata.tables else ['version_num']
        rows.sort(key=lambda row:tuple(row[k] for k in keys))
    additions={'events':{'time_policy_version':1},'daily_pulses':{'submission_meta':None},
        'commitments':{'archived_at':None},'report_periods':{'policy_meta':None}}
    tagged={name:[{k:encode(v) for k,v in {**additions.get(name,{}),**row}.items()} for row in rows] for name,rows in decoded.items()}
    engine=create_engine(test_url,hide_parameters=True)
    restore_key=generate_symmetric_key()
    try:verified=restore_postgres_isolated(pack({'format':1,'tables':tagged},restore_key),restore_key,engine)
    finally:engine.dispose()
    from zoneinfo import ZoneInfo
    from ahsan_os.services.event_store import canonical_hash
    counts={name:len(rows) for name,rows in decoded.items() if name in {'events','daily_pulses','commitments','xp_ledger','report_periods','report_revisions','projection_outbox'}}
    versions=[r.get('version_num') for r in decoded.get('alembic_version',[])]
    print(json.dumps({**verified,'migration_heads':versions,'affected_row_counts':counts,
        'open_commitments':sum(r.get('status') in {'proposed','confirmed','in_progress'} for r in decoded.get('commitments',[])),
        'published_periods':[{'kind':r['period_type'],'start':r['period_start'].isoformat(),'end':r['period_end'].isoformat()} for r in decoded.get('report_periods',[]) if r.get('published_at')],
        'existing_event_dates_hash':canonical_hash([(r['event_id'],str(r['operational_date'])) for r in sorted(decoded.get('events',[]),key=lambda x:x['event_id'])])}))


def status():
    data=json.loads(cli('status','--project',PROJECT,'--environment',ENVIRONMENT,'--json'))
    print(json.dumps({'deployments':[{'service_id':n['node']['serviceId'],
        'active':[{'id':v['id'],'status':v['status']} for v in n['node']['activeDeployments']]}
        for e in data['environments']['edges'] for n in e['node']['serviceInstances']['edges']]}))


def configure_time(effective):
    import httpx
    from zoneinfo import ZoneInfo
    from tools.verify_staging import _load_secrets
    at=datetime.fromisoformat(effective)
    if not at.tzinfo or at<=datetime.now(timezone.utc):raise ValueError('Activation must be a future aware instant')
    local=at.astimezone(ZoneInfo('Asia/Karachi'))
    if any((local.hour,local.minute,local.second,local.microsecond)):raise ValueError('Activation must be Karachi midnight')
    with httpx.Client(base_url='https://api-production-c68a.up.railway.app',
        headers={'Authorization':'Bearer '+_load_secrets()['CORE_SERVICE_SECRET']},timeout=30) as client:
        caps=client.get('/v1/capabilities');caps.raise_for_status()
        if caps.json().get('contract_version')!=4:raise ValueError('Core contract 4 is required first')
        connections=client.get('/v1/connections/status');connections.raise_for_status()
        worker=next(x for x in connections.json()['connections'] if x['integration']=='cloud_worker')
        if worker.get('details',{}).get('contract_version')!=4:raise ValueError('Compatible worker is required first')
    changes={'CALENDAR_DAY_EFFECTIVE_AT':at.astimezone(timezone.utc).isoformat(),
        'REPORTING_TIMEZONE':'Asia/Karachi','REPORT_PUBLICATION_HOUR':'8','PROACTIVE_ANOMALIES_ENABLED':'false'}
    for service in ('api','worker'):
        current=variables(service)
        if current.get('CALENDAR_DAY_EFFECTIVE_AT') and datetime.fromisoformat(current['CALENDAR_DAY_EFFECTIVE_AT'])!=at:
            raise ValueError('Time policy already configured differently; do not reset it')
        if current.get('OPENAI_MODEL')!='gpt-6-luna' or current.get('OPENAI_MONTHLY_HARD_CEILING_USD')!='5':
            raise ValueError('Unexpected model or ceiling; no configuration changes applied')
    for service in ('api','worker'):
        current=variables(service)
        for name,value in changes.items():
            if current.get(name)!=value:
                cli('variable','set',name,'--stdin','--skip-deploys','--json','--project',PROJECT,
                    '--environment',ENVIRONMENT,'--service',service,input=value)
    print(json.dumps({'configuration_staged':True,'effective_at':changes['CALENDAR_DAY_EFFECTIVE_AT'],
        'local_activation':local.isoformat(),'publication_hour':8,'anomaly_outreach':False,'redeploy_both_services_required':True}))


def compare_backups(before,after):
    key=read_key(ROOT/'data/keys/backup_encryption.key')
    def read(path):
        data=Path(path).read_bytes()
        if not data.startswith(MAGIC):raise ValueError('Unsupported backup')
        return json.loads(zlib.decompress(decrypt_secret(data[len(MAGIC):],key)))['tables']
    old,new=read(before),read(after);checks={}
    for table,identity,fields in [('events','event_id',['operational_date','occurred_at_utc']),
        ('xp_ledger','xp_id',None),('report_revisions','revision_id',['content','input_hash']),
        ('report_periods','report_id',['period_start','period_end','published_at','input_snapshot','snapshot_hash'])]:
        rows=old.get(table,[]);later=new.get(table,[])
        if table=='xp_ledger' and rows:
            from ahsan_os.models import XPLedger
            identity=next(iter(XPLedger.__table__.primary_key.columns)).name
        indexed={r[identity]:r for r in later};changed=0;missing=0
        for row in rows:
            current=indexed.get(row[identity])
            if current is None:missing+=1;continue
            if any(current.get(k)!=v for k,v in row.items() if fields is None or k in fields):changed+=1
        checks[table]={'checked':len(rows),'changed':changed,'missing':missing}
    heads=[decode(r['version_num']) for r in new.get('alembic_version',[])]
    ok=all(not x['changed'] and not x['missing'] for x in checks.values()) and heads==['0013_time_policy']
    print(json.dumps({'historical_integrity_preserved':ok,'checks':checks,'migration_heads':heads}))
    if not ok:raise ValueError('Post-release integrity check failed')


def main():
    parser=argparse.ArgumentParser();sub=parser.add_subparsers(dest='operation',required=True)
    sub.add_parser('capture-config');sub.add_parser('status')
    time=sub.add_parser('configure-time');time.add_argument('--effective-at',required=True)
    compare=sub.add_parser('compare-backups');compare.add_argument('before');compare.add_argument('after')
    audit=sub.add_parser('audit-backup');audit.add_argument('path');audit.add_argument('--test-postgres-url',required=True)
    args=parser.parse_args()
    if args.operation=='capture-config':capture_config()
    elif args.operation=='status':status()
    elif args.operation=='configure-time':configure_time(args.effective_at)
    elif args.operation=='compare-backups':compare_backups(args.before,args.after)
    else:audit_backup(args.path,args.test_postgres_url)


if __name__=='__main__':
    try:main()
    except Exception as error:
        print(json.dumps({'operation_failed':True,'category':type(error).__name__}));raise SystemExit(1)
