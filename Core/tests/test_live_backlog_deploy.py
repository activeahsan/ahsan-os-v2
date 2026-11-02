"""Provider-free guards for the approved release operator, not live acceptance."""
from datetime import datetime,timezone
import hashlib
import json
from types import SimpleNamespace
import pytest
from tools import live_backlog_deploy as release


def setup_anchor(tmp_path,monkeypatch):
    root=tmp_path/'Core';(root/'data/monitoring').mkdir(parents=True)
    stage=tmp_path/'stage';stage.mkdir();(stage/'web.py').write_text('verified')
    manifest=root/'source.json'
    manifest.write_text(json.dumps({'stage':str(stage),'files':{
        'web.py':hashlib.sha256(b'verified').hexdigest()}}))
    encrypted=tmp_path/'encrypted.bin';encrypted.write_bytes(b'encrypted fixture')
    receipt={'encrypted_backup':str(encrypted),'sha256':hashlib.sha256(encrypted.read_bytes()).hexdigest(),
        'migration_heads':['0013_time_policy'],'readonly':True,'restore':{'verified_tables':41},
        'postgres_restore':{'restore_backend':'postgresql_transactional_schema'},
        'created_at':datetime.now(timezone.utc).isoformat()}
    report=root/'data/monitoring/live-recovery-backup-20261019.json'
    report.write_text(json.dumps(receipt))
    monkeypatch.setattr(release,'ROOT',root)
    monkeypatch.setattr(release,'MANIFEST',manifest)
    monkeypatch.setattr(release,'DIGEST',hashlib.sha256(manifest.read_bytes()).hexdigest())
    return stage,report,receipt,encrypted


def test_gates_accept_verified_anchor(tmp_path,monkeypatch):
    stage,_,_,_=setup_anchor(tmp_path,monkeypatch)
    assert release.gates()[0]==stage


@pytest.mark.parametrize('failure',['source','backup','restore','migration'])
def test_gates_fail_closed(tmp_path,monkeypatch,failure):
    stage,report,receipt,encrypted=setup_anchor(tmp_path,monkeypatch)
    if failure=='source':(stage/'web.py').write_text('changed')
    elif failure=='backup':encrypted.write_bytes(b'changed')
    elif failure=='restore':receipt['postgres_restore']={};report.write_text(json.dumps(receipt))
    else:receipt['migration_heads']=['unexpected'];report.write_text(json.dumps(receipt))
    with pytest.raises(ValueError):release.gates()


def test_worker_upload_requires_observe_and_empty_recovery(monkeypatch,tmp_path):
    state={'WORKER_EXECUTION_MODE':'normal','WORKER_RECOVERY_ACTION_ID':'old',
        'WORKER_RECOVERY_FINGERPRINT':'old'}
    events=[]
    (tmp_path/'data/monitoring').mkdir(parents=True)
    monkeypatch.setattr(release,'ROOT',tmp_path)
    monkeypatch.setattr(release,'gates',lambda:(tmp_path,{'sha256':'fixture'}))
    monkeypatch.setattr(release,'variables',lambda service:dict(state))
    def cli(*args,**kwargs):
        if args[:2]==('variable','set'):
            state[args[2]]=kwargs['input'];events.append(args[2]);return '{}'
        return json.dumps([{'id':'synthetic','status':'INITIALIZING'}])
    def upload(*args,**kwargs):
        assert state=={'WORKER_EXECUTION_MODE':'observe','WORKER_RECOVERY_ACTION_ID':'','WORKER_RECOVERY_FINGERPRINT':''}
        events.append('upload');return SimpleNamespace(returncode=0)
    monkeypatch.setattr(release,'cli',cli)
    monkeypatch.setattr(release.subprocess,'run',upload)
    monkeypatch.setenv('AHSAN_RAILWAY_BIN','synthetic')
    monkeypatch.setattr('sys.argv',['operator','worker'])
    release.main()
    assert events[-1]=='upload'
