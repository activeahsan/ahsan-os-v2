"""Bind the verified personal bot to its owner's private DM; start no workers."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).parent))


def prepare(manifest_path):
    from host import load
    from ahsan_os.crypto import decrypt_secret,encrypt_secret
    from ahsan_os.services.discord_channel import api
    from ahsan_os.settings import Settings
    import os
    m,state,config,key=load(manifest_path)
    connection=json.loads(decrypt_secret((state/'discord-connection.bin').read_bytes(),key))
    previous=os.environ.copy()
    try:
        os.environ.update(config['api']);os.environ.update({k:v for k,v in connection.items() if k.startswith('DISCORD_')})
        s=Settings(_env_file=None)
        channel=asyncio.run(api(s,'POST','/users/@me/channels',{'recipient_id':s.discord_owner_id}))
        if channel.get('type')!=1 or len(channel.get('recipients',[]))!=1 or channel['recipients'][0]['id']!=s.discord_owner_id:
            raise ValueError('Owner-only DM destination verification failed')
    finally:
        os.environ.clear();os.environ.update(previous)
    for role in ('api','worker'):
        config[role].update({k:v for k,v in connection.items() if k.startswith('DISCORD_')})
        config[role].update(NOTIFICATION_CHANNEL='discord',DISCORD_DM_CHANNEL_ID=channel['id'])
    Path(m['config_ciphertext']).write_bytes(encrypt_secret(json.dumps(config).encode(),key))
    m['discord_gateway_enabled']=True
    manifest_path.write_text(json.dumps(m,indent=2),encoding='utf-8')
    result={'credential_verified':True,'owner_only_dm':True,'gateway_enabled':True,
            'worker_enabled':m['worker_enabled'],'dm_url':'https://discord.com/channels/@me/'+channel['id']}
    (state/'discord-setup-status.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--manifest',required=True,type=Path);a=p.parse_args()
    try:print(json.dumps(prepare(a.manifest)))
    except Exception as exc:
        print(json.dumps({'ok':False,'category':type(exc).__name__,'worker_enabled':False}));raise SystemExit(1) from None
