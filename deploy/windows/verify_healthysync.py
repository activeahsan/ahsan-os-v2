"""Non-mutating public receiver checks; never send fake Health measurements."""
import json
from pathlib import Path
import sys
from host import load

def verify(path):
    import httpx
    m,state,c,key=load(path)
    secret=c['api']['HEALTHYSYNC_INGEST_SECRET']
    headers={'Authorization':'Bearer '+secret}
    with httpx.Client(base_url=m['public_url'],timeout=25) as client:
        denied=client.get('/api/apple-health/status')
        ready=client.get('/api/apple-health/status',headers=headers)
        core=client.get('/v1/capabilities',headers=headers)
        if denied.status_code!=401 or core.status_code!=401:raise RuntimeError('Credential scope check failed')
        ready.raise_for_status();data=ready.json()
        if not data.get('ready'):raise RuntimeError('Receiver not ready')
        return {'https_receiver_ready':True,'anonymous_denied':True,'health_token_cannot_read_core':True,
            'supported_quantity_types':len(data['supported_quantity_types']),'schema_versions':data['schema_versions'],
            'phone_delivery_verified':False,'production_measurements_written':False}

if __name__=='__main__':
    try:print(json.dumps(verify(Path(sys.argv[1]))))
    except Exception as exc:
        print(json.dumps({'ok':False,'category':type(exc).__name__}));raise SystemExit(1) from None
