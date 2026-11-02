"""Owner-authorized synthetic storage pilot. Never print pairing/device secrets."""
import json
import uuid
import httpx
from .cloud_vault_migration import credentials,OUTPUT
from .configure_railway_staging import PUBLIC_BASE_URL


def main():
    prefix='cloud-vault-smoke-'+uuid.uuid4().hex
    owner={'Authorization':'Bearer '+credentials()}
    checks=[]
    device_id=None
    with httpx.Client(base_url=PUBLIC_BASE_URL,timeout=60) as c:
        status=c.get('/v1/vault/admin/status',headers=owner).json()
        assert status['enabled'] and not status['cloud_writer_enabled']
        try:
            pair=c.post('/v1/vault/admin/pair',headers=owner);pair.raise_for_status()
            paired=c.post('/v1/vault/pair/redeem',json={'code':pair.json()['code'],'label':'Synthetic migration check'})
            paired.raise_for_status();d=paired.json();device_id=d['device_id']
            auth={'Authorization':'Bearer '+d['token']}
            assert c.post('/v1/vault/pair/redeem',json={'code':pair.json()['code'],'label':'Replay'}).status_code==401
            assert c.get('/v1/events',headers=auth).status_code==401
            checks.extend(['one_use_pairing','device_scope'])
            body={'operation_id':prefix+'-create','kind':'create','path':'90 System/'+prefix+'.md','content':'Synthetic sync fixture; excluded from personal coaching.'}
            r=c.post('/v1/vault/operations',headers=auth,json=body);r.raise_for_status();first=r.json()
            assert c.post('/v1/vault/operations',headers=auth,json=body).json()==first
            assert c.post('/v1/vault/operations',headers=auth,json={**body,'content':'Different request'}).status_code==409
            checks.append('idempotent_create_and_fingerprint')
            doc=first['document_id']
            update={'operation_id':prefix+'-update','kind':'update','document_id':doc,'base_revision':first['revision'],'content':'Synthetic remote edit.'}
            r=c.post('/v1/vault/operations',headers=auth,json=update);r.raise_for_status();latest=r.json()
            stale={**update,'operation_id':prefix+'-stale','content':'Synthetic local edit.'}
            r=c.post('/v1/vault/operations',headers=auth,json=stale)
            assert r.status_code==409;conflict=r.json()
            details=c.get('/v1/vault/conflicts/'+conflict['conflict_id'],headers=auth).json()
            assert details['base']['content']==body['content'] and details['local_operation']['content']==stale['content']
            assert details['remote']['content']==update['content'];checks.append('base_local_remote_preserved')
            resolve={'operation_id':prefix+'-resolve','kind':'resolve','document_id':doc,'base_revision':latest['revision'],
                'conflict_id':conflict['conflict_id'],'resolution':'merged','content':'Synthetic merged edit.','confirmed':True}
            r=c.post('/v1/vault/operations',headers=auth,json=resolve);r.raise_for_status();latest=r.json()
            for kind in ['rename','archive','restore','archive']:
                op={'operation_id':prefix+'-'+kind+'-'+str(latest['revision']),'kind':kind,'document_id':doc,'base_revision':latest['revision']}
                if kind=='rename':op['path']='90 System/'+prefix+'-renamed.md'
                r=c.post('/v1/vault/operations',headers=auth,json=op);r.raise_for_status();latest=r.json()
                assert latest['document_id']==doc
            assert latest['archived'];checks.extend(['confirmed_resolution','stable_identity_rename_archive_restore'])
        finally:
            if device_id:
                revoked=c.post('/v1/vault/admin/devices/'+device_id+'/revoke',headers=owner)
                revoked.raise_for_status()
                assert c.get('/v1/vault/manifest',headers=auth).status_code==401
                checks.append('revoked_device_rejected')
    OUTPUT.mkdir(parents=True,exist_ok=True)
    (OUTPUT/'synthetic-cloud-sync-verification.json').write_text(json.dumps({'passed':checks,'personal_records_modified':False},indent=2))
    print(json.dumps({'passed':checks,'personal_records_modified':False}))


if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(json.dumps({'passed':False,'failure_category':type(exc).__name__}));raise SystemExit(1)
