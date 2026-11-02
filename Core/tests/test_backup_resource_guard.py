import pytest
from ahsan_os.vault_models import CloudVault,CloudBackupRun
from ahsan_os.services.cloud_backup import run_scheduled_backup

def test_large_backup_uses_stream_not_legacy_snapshot(session,settings,monkeypatch,tmp_path):
    import shutil
    settings=settings.model_copy(update={'cloud_backup_enabled':True})
    from ahsan_os.crypto import generate_symmetric_key
    settings.cloud_backup_encryption_key=generate_symmetric_key()
    session.add(CloudVault(user_id=settings.user_id,stored_bytes=65*1024*1024));session.commit()
    def forbidden(*a,**kw):raise AssertionError('unbounded export/provider reached')
    monkeypatch.setattr('ahsan_os.services.cloud_backup.snapshot',forbidden)
    saved=tmp_path/'encrypted-copy'
    def upload(*a,**kw):
        assert kw.get('encrypted_path') and 'payload' not in kw
        shutil.copyfile(kw['encrypted_path'],saved);return {'file_id':'synthetic'}
    monkeypatch.setattr('ahsan_os.connectors.google.upload_encrypted_backup',upload)
    monkeypatch.setattr('ahsan_os.connectors.google.download_encrypted_backup_file',lambda s,st,i,p:shutil.copyfile(saved,p))
    monkeypatch.setattr('ahsan_os.connectors.google.prune_verified_backup_tier',lambda *a:None)
    result=run_scheduled_backup(session,settings)
    assert result['verified_rows']>=1
    assert settings.cloud_backup_enabled

def test_existing_backup_run_does_not_retry_large_export(session,settings,monkeypatch):
    from datetime import datetime,timezone
    settings=settings.model_copy(update={'cloud_backup_enabled':True})
    session.add(CloudBackupRun(backup_date=datetime.now(timezone.utc).date().isoformat(),status='failed',failure_category='MemoryError'))
    session.add(CloudVault(user_id=settings.user_id,stored_bytes=100*1024*1024));session.commit()
    assert run_scheduled_backup(session,settings) is None

def test_disabled_backup_has_no_export(session,settings,monkeypatch):
    settings=settings.model_copy(update={'cloud_backup_enabled':False})
    monkeypatch.setattr('ahsan_os.services.cloud_backup.snapshot',lambda *_:pytest.fail('unexpected export'))
    assert run_scheduled_backup(session,settings) is None
