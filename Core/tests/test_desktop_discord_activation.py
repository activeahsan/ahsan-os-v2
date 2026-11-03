"""Provider-denied desktop activation using synthetic encrypted configuration."""
import importlib.util
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from datetime import datetime,timezone
from cryptography.fernet import Fernet


def test_activation_preserves_windows_dns_environment(tmp_path,monkeypatch):
    from ahsan_os.crypto import encrypt_secret,decrypt_secret
    from ahsan_os import settings
    from ahsan_os.services import discord_channel
    path=Path(__file__).resolve().parents[2]/'deploy/windows/activate_host.py'
    spec=importlib.util.spec_from_file_location('desktop_discord_activate',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    key=Fernet.generate_key().decode();manifest=tmp_path/'host.json';cipher=tmp_path/'runtime.bin'
    config={role:{'ENVIRONMENT':'test'} for role in ('api','worker')}
    source=tmp_path/'source.bin';source.write_bytes(encrypt_secret(json.dumps(config).encode(),key))
    m={'worker_enabled':False,'worker_effective_at':datetime.now(timezone.utc).isoformat(),'config_ciphertext':str(cipher)}
    monkeypatch.setitem(sys.modules,'host',SimpleNamespace(load=lambda p:(m,tmp_path,config,key)))
    monkeypatch.setenv('SystemRoot','synthetic-windows-system')
    s=SimpleNamespace(notification_channel='discord',discord_dm_channel_id='123',discord_guild_id='456',
        openai_monthly_hard_ceiling_usd=5,validate_for_cloud=lambda:None)
    monkeypatch.setattr(settings,'Settings',lambda **kw:s)
    monkeypatch.setattr(discord_channel,'configured',lambda s:True)
    calls=[]
    async def verify(s):
        assert os.environ['SystemRoot']=='synthetic-windows-system'
        calls.append(True)
    monkeypatch.setattr(discord_channel,'verify_destination',verify)
    (tmp_path/'discord-gateway-status.json').write_text(json.dumps({'state':'connected','channel_id':'123',
        'guild_id':'456','at':datetime.now(timezone.utc).isoformat()}))
    result=module.activate(manifest,source,enable_worker=True)
    assert result['worker_enabled'] and len(calls)==2
    assert datetime.fromisoformat(result['worker_effective_at'])>datetime.now(timezone.utc)
    saved=json.loads(decrypt_secret(cipher.read_bytes(),key))
    assert saved['api']['ACCOUNTABILITY_EFFECTIVE_AT']==saved['worker']['ACCOUNTABILITY_EFFECTIVE_AT']
