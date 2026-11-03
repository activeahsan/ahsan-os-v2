"""Set a fresh prospective desktop cutover, preserving canonical owner policies."""
import argparse
from datetime import datetime,timedelta,timezone
import json
from pathlib import Path
import os
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'Core'))
sys.path.insert(0,str(Path(__file__).parent))


def activate(manifest_path,source_config,*,enable_worker=False):
    from host import load
    from ahsan_os.crypto import decrypt_secret,encrypt_secret
    from ahsan_os.settings import Settings
    from ahsan_os.services.telegram import telegram_token
    m,state,config,key=load(manifest_path)
    source=json.loads(decrypt_secret(source_config.read_bytes(),key))
    cutover=datetime.now(timezone.utc)+timedelta(minutes=2)
    for role,values in config.items():
        values['ENVIRONMENT']=source[role]['ENVIRONMENT']
        if enable_worker:values['ACCOUNTABILITY_EFFECTIVE_AT']=cutover.isoformat()
        previous=os.environ.copy()
        try:
            # Match the supervisor's environment: Windows DNS requires system
            # variables such as SystemRoot. Clearing them breaks fresh lookups.
            os.environ.update(values)
            s=Settings(_env_file=None);s.validate_for_cloud()
            if s.notification_channel=='discord':
                from ahsan_os.services.discord_channel import configured,verify_destination
                import asyncio
                if not configured(s):raise ValueError('Configured Discord destination unavailable')
                if enable_worker:
                    asyncio.run(verify_destination(s))
                    gateway=json.loads((state/'discord-gateway-status.json').read_text())
                    if (gateway.get('state')!='connected' or gateway.get('channel_id')!=s.discord_dm_channel_id
                            or gateway.get('guild_id','')!=s.discord_guild_id
                            or datetime.now(timezone.utc)-datetime.fromisoformat(gateway['at'])>timedelta(minutes=2)):
                        raise ValueError('Fresh matching Discord gateway required before activation')
            elif not telegram_token(s):raise ValueError('Configured Telegram token unavailable')
            if s.openai_monthly_hard_ceiling_usd!=5:raise ValueError('Preserved spending ceiling check failed')
        finally:
            os.environ.clear();os.environ.update(previous)
    Path(m['config_ciphertext']).write_bytes(encrypt_secret(json.dumps(config).encode(),key))
    if enable_worker:
        m['worker_effective_at']=cutover.isoformat();m['worker_enabled']=True
    manifest_path.write_text(json.dumps(m,indent=2),encoding='utf-8')
    return {'worker_enabled':m['worker_enabled'],'worker_effective_at':m['worker_effective_at'],
            'environment_and_bot_selection_preserved':True}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--manifest',type=Path,required=True);p.add_argument('--source-config',type=Path,required=True)
    p.add_argument('--enable-worker',action='store_true');a=p.parse_args()
    try:print(json.dumps(activate(a.manifest,a.source_config,enable_worker=a.enable_worker)))
    except Exception as exc:
        print(json.dumps({'ok':False,'category':type(exc).__name__}));raise SystemExit(1) from None
