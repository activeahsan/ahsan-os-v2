"""Read-only live MCP parity checks. Sites credential is accepted only on stdin."""
import json,sys,getpass
from pathlib import Path
import httpx
from tools.verify_staging import _load_secrets


def main():
    token=json.loads(getpass.getpass('Sites credential (hidden): '))['token']
    origin='https://ahsan-os.ahsanzulfiqar1234567.chatgpt.site'
    headers={'OAI-Sites-Authorization':'Bearer '+token,'Content-Type':'application/json'}
    secret=_load_secrets()['CORE_SERVICE_SECRET']
    with httpx.Client(timeout=25) as client:
        # Do not follow sign-in redirects and accidentally claim authenticated access.
        def rpc(method,params=None):
            r=client.post(origin+'/mcp',headers=headers,json={'jsonrpc':'2.0','id':1,'method':method,**({'params':params} if params is not None else {})})
            if r.status_code!=200:raise RuntimeError('MCP HTTP status '+str(r.status_code))
            data=r.json()
            if 'error' in data:raise RuntimeError('MCP method rejected')
            return data['result']
        def read(name,args={}):
            r=rpc('tools/call',{'name':name,'arguments':args})
            if r.get('isError'):raise RuntimeError('MCP read failed')
            data=r['structuredContent']
            if data.get('read_only') is not True or data.get('scope')!='dashboard_safe':raise RuntimeError('MCP scope mismatch')
            return data['data']
        def core(path):
            r=client.get('https://api-production-c68a.up.railway.app'+path,headers={'Authorization':'Bearer '+secret});r.raise_for_status();return r.json()
        tools=rpc('tools/list')['tools']
        expected={'get_workspace_today','query_commitments','get_reminder_evidence','read_event_receipt'}
        checks={'four_read_only_tools':{t['name'] for t in tools}==expected and all(t['annotations']['readOnlyHint'] for t in tools)}
        c=read('query_commitments',{'status':'all'})
        original=core('/v1/dashboard/calendar')['commitments']
        expected_rows=original[:20]
        checks['same_canonical_id_status_revision']=c['commitments']==expected_rows
        checks['honest_commitment_truncation']=c['possibly_truncated']==(len(original)>20 or len(original)>=100)
        day=read('get_workspace_today');today=core('/v1/dashboard/today')
        checks['same_daily_ratings']=day.get('pulse')==today.get('daily_pulse')
        checks['same_daily_date']=day.get('date')==today.get('operational_date')
        reminders=read('get_reminder_evidence');routine=core('/v1/routine')['preferences']
        checks['same_checkin_schedule']=all(reminders['routine'].get(k)==routine.get(k) for k in ('morning','evening','quiet_start','quiet_end'))
        checks['scheduler_evidence_returned']='decisions' in reminders
        evidence=next((x['evidence_event_id'] for x in original if x.get('evidence_event_id')),None)
        if evidence:
            record=read('read_event_receipt',{'event_id':evidence})
            checks['completion_evidence_resolves']=record['record']['event_id']==evidence
            checks['no_device_download_claim']=record.get('local_content_available_in_browser') is False
        refused=rpc('tools/call',{'name':'commitment_complete','arguments':{'confirmed':True}})
        checks['write_tool_rejected']=refused.get('isError') is True
        unauth=client.post(origin+'/mcp',json={'jsonrpc':'2.0','id':1,'method':'tools/list'})
        checks['unauthenticated_not_tool_result']=unauth.status_code!=200 or 'result' not in unauth.json()
    result={'checks':checks,'passed':sum(checks.values()),'failed':sum(not v for v in checks.values()),
        'transport':'direct authenticated production MCP and Core HTTP reads',
        'chatgpt_model_tool_invocation':False,'mobile_verified':False,'pc_off_verified':False,
        'provider_writes':0,'model_calls':0,'returned_private_text_printed':False}
    Path('docs/monitoring/staged-pilot-live-mcp-20261017.json').write_text(json.dumps(result,indent=2),encoding='utf8')
    print(json.dumps(result))


if __name__=='__main__':
    try:main()
    except Exception as e:
        print(json.dumps({'live_mcp_incomplete':True,'category':type(e).__name__,'detail':str(e) if isinstance(e,RuntimeError) else 'Inspect sanitized deployment diagnostics'}));raise SystemExit(1)
