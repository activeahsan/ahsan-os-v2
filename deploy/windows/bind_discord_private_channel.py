"""Bind an explicitly approved existing channel only after privacy readback.

Never creates a channel, changes Discord permissions or starts the worker.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).parent))


def bind(manifest_path,guild_id,channel_id):
    from host import load
    from ahsan_os.settings import Settings
    from ahsan_os.crypto import encrypt_secret
    from ahsan_os.services.discord_channel import verify_destination
    m,state,config,key=load(manifest_path)
    if m.get('worker_enabled'):raise ValueError('Worker must be paused during destination change')
    if not guild_id.isdigit() or not channel_id.isdigit():raise ValueError('Exact Discord identifiers required')
    previous=os.environ.copy()
    try:
        os.environ.update(config['api']);os.environ.update(DISCORD_GUILD_ID=guild_id,DISCORD_DM_CHANNEL_ID=channel_id)
        settings=Settings(_env_file=None)
        asyncio.run(verify_destination(settings))
    finally:
        os.environ.clear();os.environ.update(previous)
    for role in ('api','worker'):
        config[role].update(DISCORD_GUILD_ID=guild_id,DISCORD_DM_CHANNEL_ID=channel_id,NOTIFICATION_CHANNEL='discord')
    Path(m['config_ciphertext']).write_bytes(encrypt_secret(json.dumps(config).encode(),key))
    result={'private_channel_verified':True,'worker_enabled':False,'guild_id':guild_id,'channel_id':channel_id,
            'url':f'https://discord.com/channels/{guild_id}/{channel_id}'}
    (state/'discord-private-channel-status.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--manifest',required=True,type=Path)
    p.add_argument('--guild-id',required=True);p.add_argument('--channel-id',required=True);a=p.parse_args()
    try:print(json.dumps(bind(a.manifest,a.guild_id,a.channel_id)))
    except Exception as exc:
        print(json.dumps({'ok':False,'category':type(exc).__name__,'worker_enabled':False}));raise SystemExit(1) from None
