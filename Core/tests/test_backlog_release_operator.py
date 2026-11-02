"""Provider-free tests of operator tooling, not evidence of a live backup."""
import json
import subprocess
import pytest
from tools import backlog_production_release as operator


def test_backup_output_is_sanitized_and_transport_restored(monkeypatch,capsys):
    from tools import backup_cloud_snapshot as existing
    original=subprocess.run
    monkeypatch.setattr(operator,'approved_source',lambda:{})
    def fake():
        print(json.dumps({'token':'synthetic-secret','private_text':'not for output'}))
        print(json.dumps({'temporary_backup_access_removed':True,'token':'synthetic-secret'}))
        raise RuntimeError('synthetic failure')
    monkeypatch.setattr(existing,'main',fake)
    with pytest.raises(RuntimeError):operator.backup()
    assert subprocess.run is original
    output=capsys.readouterr().out
    assert 'synthetic-secret' not in output and 'not for output' not in output
    assert json.loads(output)=={'temporary_backup_access_removed':True}


def test_approved_manifest_digest_cannot_be_substituted(tmp_path,monkeypatch):
    manifest=tmp_path/'manifest.json';manifest.write_text('{}')
    monkeypatch.setattr(operator,'MANIFEST',manifest)
    with pytest.raises(ValueError,match='manifest changed'):operator.approved_source()
