"""Only synthetic snapshots; production paths and providers are never selected."""
import importlib.util
import json
import os
from pathlib import Path
import pytest
from ahsan_os.crypto import generate_symmetric_key


@pytest.mark.skipif(os.name!='nt',reason='Windows backup lock')
def test_backup_publishes_only_authenticated_archive_and_retains_last_success(session,tmp_path,monkeypatch):
    path=Path(__file__).resolve().parents[2]/'deploy/windows/host.py'
    spec=importlib.util.spec_from_file_location('desktop_backup_host',path)
    host=importlib.util.module_from_spec(spec);spec.loader.exec_module(host)
    import sqlalchemy
    from ahsan_os.services import stream_backup
    monkeypatch.setattr(sqlalchemy,'create_engine',lambda *a,**kw:session.get_bind())
    key=generate_symmetric_key();config={'api':{'DATABASE_URL':'sqlite+pysqlite:///:memory:'}}
    first=host.backup({},tmp_path,config,key)
    assert first['authenticated_footer'] and Path(first['path']).exists()
    status=json.loads((tmp_path/'backup-status.json').read_text())
    assert status['state']=='completed' and status['last_success']['sha256']==first['sha256']
    def broken(engine,path,key,**kw):
        Path(path).write_bytes(b'synthetic-incomplete-ciphertext')
        raise RuntimeError('synthetic failure must not leak private details')
    monkeypatch.setattr(stream_backup,'write_snapshot',broken)
    with pytest.raises(RuntimeError):host.backup({},tmp_path,config,key)
    failed=json.loads((tmp_path/'backup-status.json').read_text())
    assert failed['state']=='failed' and failed['failure_category']=='RuntimeError'
    assert failed['last_success']==status['last_success']
    assert len(list((tmp_path/'backups').glob('*.aosvaultbak')))==1
    assert len(list((tmp_path/'backups').glob('*.partial')))==1
    assert 'private details' not in (tmp_path/'backup-status.json').read_text()


def test_replacement_configuration_preserves_discord_but_keeps_worker_off(tmp_path):
    from ahsan_os.crypto import encrypt_secret,decrypt_secret
    path=Path(__file__).resolve().parents[2]/'deploy/windows/configure_host.py'
    spec=importlib.util.spec_from_file_location('desktop_recovery_config',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    state=tmp_path/'new-runtime';state.mkdir()
    (state/'restore-receipt.json').write_text(json.dumps({'exact_committed_readback':True}))
    key=generate_symmetric_key();keyfile=tmp_path/'separate.key';keyfile.write_text(key)
    source=tmp_path/'source.bin'
    values={'ENVIRONMENT':'test','NOTIFICATION_CHANNEL':'discord','DISCORD_GUILD_ID':'123','DISCORD_DM_CHANNEL_ID':'456'}
    source.write_bytes(encrypt_secret(json.dumps({'api':values,'worker':values}).encode(),key))
    database={'DATABASE_URL':'sqlite+pysqlite:///:memory:','postgres_bin':str(tmp_path/'bin'),
        'postgres_port':5432,'postgres_data':str(state/'postgres-data')}
    (state/'database-config.bin').write_bytes(encrypt_secret(json.dumps(database).encode(),key))
    module.configure(state,source,keyfile,tmp_path/'synthetic-archive','https://synthetic.example')
    manifest=json.loads((state/'host.json').read_text())
    assert manifest['worker_enabled'] is False and manifest['discord_gateway_enabled'] is True
    recovered=json.loads(decrypt_secret((state/'runtime-config.bin').read_bytes(),key))
    assert recovered['worker']['DISCORD_GUILD_ID']=='123'
    assert recovered['api']['DATABASE_URL']==database['DATABASE_URL']
    assert recovered['api']['WORKER_JOBS_NOT_BEFORE']==recovered['worker']['WORKER_JOBS_NOT_BEFORE']
