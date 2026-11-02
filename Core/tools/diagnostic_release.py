"""Approved two-flag release operations; secrets and conversation packets stay private."""
import argparse
import json
from pathlib import Path
import httpx
from ahsan_os.crypto import decrypt_secret, read_key
from ahsan_os.services.conversation_contract import BUILD
from tools.rollout_conversation_v4 import variables, cli, ROOT, PROJECT, ENVIRONMENT
from tools.conversation_quality_release import PROTECTED, BASE
from tools.verify_staging import _load_secrets

FLAGS=('CONVERSATION_DIAGNOSTICS_ENABLED','TELEGRAM_NATURAL_BATCH_CONFIRMATION_ENABLED')


def configure(path, enabled):
    before=json.loads(decrypt_secret(Path(path).read_bytes(),read_key(ROOT/'data/keys/backup_encryption.key')))
    current={service:variables(service) for service in ('api','worker')}
    for service,values in current.items():
        if any(before[service].get(key)!=values.get(key) for key in PROTECTED):
            raise ValueError('Protected configuration drift; no flags changed')
        if values.get('OPENAI_MODEL')!='gpt-6-luna' or values.get('OPENAI_MONTHLY_HARD_CEILING_USD')!='5':
            raise ValueError('Unexpected model or ceiling; no flags changed')
    target='true' if enabled else 'false'
    for service,values in current.items():
        for flag in FLAGS:
            if values.get(flag)!=target:
                cli('variable','set',flag,'--stdin','--skip-deploys','--json','--project',PROJECT,
                    '--environment',ENVIRONMENT,'--service',service,input=target)
    # Verify actual provider configuration before reporting staged success.
    for service in current:
        after=variables(service)
        if not all(after.get(flag)==target for flag in FLAGS):
            raise ValueError('Flag readback failed')
        if any(before[service].get(key)!=after.get(key) for key in PROTECTED):
            raise ValueError('Protected configuration changed')
    print(json.dumps({'flags_staged_and_read_back':True,'enabled':enabled,'redeploy_required':True,
                      'protected_configuration_unchanged':True}))


def verify():
    with httpx.Client(base_url=BASE,headers={'Authorization':'Bearer '+_load_secrets()['CORE_SERVICE_SECRET']},
                      timeout=30,follow_redirects=False) as client:
        caps=client.get('/v1/capabilities');caps.raise_for_status();caps=caps.json()
        if caps.get('build')!=BUILD or not caps.get('conversation_diagnostics_enabled') or not caps.get('natural_batch_confirmation_enabled'):
            raise ValueError('Expected API build/features unavailable')
        response=client.get('/v1/system/conversation-diagnostics',params={'limit':1})
        response.raise_for_status();body=response.json()
        public=client.get('/v1/system/conversation-diagnostics',headers={'Authorization':''})
        forged=client.get('/v1/system/conversation-diagnostics',params={'cursor':'forged'})
        if public.status_code not in {401,403} or forged.status_code!=422:
            raise ValueError('Diagnostic access/cursor safeguards failed')
        print(json.dumps({'build':BUILD,'diagnostic_access_enabled':True,'natural_batch_confirmation_enabled':True,
            'diagnostic_http':response.status_code,'unauthenticated_http':public.status_code,'forged_cursor_http':forged.status_code,
            'returned_turns':body.get('collected'),'remaining':body.get('remaining'),
            'encrypted_packet_present':bool(body.get('encrypted_packet')),'collector':body.get('collector_status'),
            'personal_records_or_packets_printed':False}))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='operation',required=True)
    config=sub.add_parser('configure');config.add_argument('backup');config.add_argument('--disable',action='store_true')
    sub.add_parser('verify')
    args=parser.parse_args()
    if args.operation=='configure':configure(args.backup,not args.disable)
    else:verify()


if __name__=='__main__':
    try:main()
    except Exception as error:
        print(json.dumps({'release_operation_failed':True,'category':type(error).__name__}))
        raise SystemExit(1)
