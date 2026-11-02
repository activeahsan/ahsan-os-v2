"""GET-only duplicate inventory. It never proposes completion, merges or applies repair."""
import argparse
import base64
import hashlib
import json
from datetime import datetime,timezone
import httpx
from ahsan_os.settings import Settings
from ahsan_os.services.conversation_history import decrypt_history
from ahsan_os.services.conversation_diagnostics import _cursor
from tools.verify_staging import _load_secrets


def preview(client,settings,*,since='2026-10-16T07:54:00+00:00',through='2026-10-16T08:24:00+00:00'):
    def get(path,params=None):
        r=client.get(path,params=params);r.raise_for_status();return r.json()
    active=get('/v1/dashboard/calendar')['commitments']
    removed=get('/v1/commitments/removed').get('commitments',[])
    groups={}
    for r in active:
        if r['status'] not in {'proposed','confirmed','in_progress'}:continue
        groups.setdefault(r['title'].strip().casefold(),[]).append(r)
    grouped=[(title,rows) for title,rows in groups.items() if len(rows)>1]
    if not grouped:return {'version':1,'captured_at':datetime.now(timezone.utc).isoformat(),
        'status':'no_active_duplicate_titles','active_records_inspected':sum(len(v) for v in groups.values()),
        'removed_records_returned':len(removed),'actions_applied':0,'groups':[],
        'note':'Same-title matching is an inventory heuristic, never permission to merge or remove.'}
    cursor=_cursor(settings,[since,''],through)
    packet=get('/v1/system/conversation-diagnostics',{'cursor':cursor,'limit':100})
    body=json.loads(decrypt_history(base64.b64decode(packet['encrypted_packet']),settings,purpose='diagnostics'))
    history={}
    for turn in body['turns']:
        for a in turn['actions']:
            if a['action_type']!='telegram_change':continue
            p=a['proposal'];result=p.get('result') or {}
            for item in result.get('results') or [result]:
                identity=item.get('commitment_id')
                if identity:history.setdefault(identity,[]).append({'action_id':a['action_id'],
                    'request_at':turn['position'][0],'action_state':a['status'],'result_type':item.get('type')})
    result=[]
    for title,rows in grouped:
        candidates=[]
        for r in rows:
            evidence=get('/v1/events/'+r['event_id'])['record']
            candidates.append({'id':r['id'],'status':r['status'],'revision':r['revision'],
                'origin_event_id':r['event_id'],'origin_event_created_at':evidence['created_at'],
                'commitment_created_at':None,'evidence_event_id':r.get('evidence_event_id'),
                'calendar_link_present':bool(r.get('calendar_url')),'scheduled_start':r.get('start'),
                'scheduled_end':r.get('end'),'observed_action_history':history.get(r['id'],[])})
        result.append({'title_sha256':hashlib.sha256(title.encode()).hexdigest(),'candidates':candidates,
            'related_removed_ids':[r['id'] for r in removed if r['title'].strip().casefold()==title]})
    manifest={'version':1,'captured_at':datetime.now(timezone.utc).isoformat(),'status':'review_only_not_execution_ready',
        'groups':result,'diagnostic_turns_inspected':packet['collected'],'diagnostic_remaining':packet['remaining'],
        'history_window':{'since':since,'through':through},'actions_applied':0,
        'limitations':['Current API does not expose exact commitment creation metadata; origin-event time is labelled separately.',
            'History outside this incident window was not inspected. Same title does not prove an accidental duplicate.',
            'Choose intended records and revalidate current revisions, linked effects and recoverable backup before separately approved repair.']}
    manifest['fingerprint']=hashlib.sha256(json.dumps(manifest,sort_keys=True).encode()).hexdigest()
    return manifest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--approved-live-read',action='store_true',required=True)
    args=parser.parse_args()
    config=_load_secrets()
    settings=Settings(_env_file=None,**{k.lower():v for k,v in config.items()})
    with httpx.Client(base_url='https://api-production-c68a.up.railway.app',
        headers={'Authorization':'Bearer '+config['CORE_SERVICE_SECRET']},timeout=30,follow_redirects=False) as client:
        print(json.dumps(preview(client,settings),indent=2))


if __name__=='__main__':main()
