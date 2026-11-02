import pytest
from fastapi.testclient import TestClient
from ahsan_os.api import app
from ahsan_os.database import get_session
from ahsan_os.settings import get_settings
from ahsan_os.crypto import generate_symmetric_key


def test_index_backfill_and_cloud_write_check_do_not_switch_writer(session,settings):
    from sqlalchemy import select,func
    from ahsan_os.vault_models import VaultRevision
    from ahsan_os.models import Event,XPLedger
    settings=settings.model_copy(update={'cloud_vault_enabled':True,'cloud_vault_encryption_key':generate_symmetric_key(),
        'private_recall_enabled':True,'private_index_encryption_key':generate_symmetric_key()})
    app.dependency_overrides[get_session]=lambda:session
    app.dependency_overrides[get_settings]=lambda:settings
    try:
        client=TestClient(app);auth={'Authorization':'Bearer core-secret'}
        for path in ['/v1/vault/admin/index/rebuild','/v1/vault/admin/materialization/check']:
            assert client.post(path).status_code==401
        first=client.post('/v1/vault/admin/materialization/check',headers=auth)
        assert first.status_code==200 and first.json()['status']=='saved_online'
        assert client.post('/v1/vault/admin/materialization/check',headers=auth).json()==first.json()
        assert session.scalar(select(func.count()).select_from(VaultRevision))==1
        assert client.post('/v1/vault/admin/index/rebuild',headers=auth).json()['documents_submitted']==1
        assert not settings.cloud_vault_materialization_enabled
        assert session.scalar(select(func.count()).select_from(Event))==0
        assert session.scalar(select(func.count()).select_from(XPLedger))==0
    finally:app.dependency_overrides.clear()


def test_connector_archive_is_code_only_and_delivery_owner_scoped(session,settings):
    import io,zipfile
    from ahsan_os.vault_api import connector_package
    with zipfile.ZipFile(io.BytesIO(connector_package())) as package:
        names=package.namelist()
        assert len(names)==3
        assert {name.rsplit('/',1)[1] for name in names}=={'main.js','manifest.json','styles.css'}
        assert all(name.startswith('Ahsan OS V2/.obsidian/plugins/ahsan-os-sync/') for name in names)
    app.dependency_overrides[get_session]=lambda:session
    app.dependency_overrides[get_settings]=lambda:settings
    try:
        assert TestClient(app).post('/v1/vault/admin/connector/send').status_code==401
    finally:app.dependency_overrides.clear()


def test_drive_verification_is_owner_only_and_does_not_activate_flags(session,settings,monkeypatch):
    settings=settings.model_copy(update={'cloud_backup_encryption_key':generate_symmetric_key()})
    app.dependency_overrides[get_session]=lambda:session
    app.dependency_overrides[get_settings]=lambda:settings
    calls=[]
    def verify(s,c):
        calls.append(True)
        return {'drive_readback_verified':True,'verified_tables':40}
    monkeypatch.setattr('ahsan_os.services.cloud_backup.verify_drive_backup',verify)
    try:
        client=TestClient(app)
        assert client.post('/v1/vault/admin/backup/verify-drive').status_code==401
        assert not calls
        assert client.post('/v1/vault/admin/backup/verify-drive',headers={'Authorization':'Bearer core-secret'}).json()['drive_readback_verified']
        assert not settings.cloud_vault_enabled and not settings.cloud_backup_enabled
        def fail(s,c):raise ValueError('private note or secret must not escape')
        monkeypatch.setattr('ahsan_os.services.cloud_backup.verify_drive_backup',fail)
        response=client.post('/v1/vault/admin/backup/verify-drive',headers={'Authorization':'Bearer core-secret'})
        assert response.status_code==503 and 'must not escape' not in response.text
    finally:app.dependency_overrides.clear()


def test_device_api_scope_body_validation_and_durable_conflicts(session,settings):
    settings=settings.model_copy(update={'cloud_vault_enabled':True,'cloud_vault_encryption_key':generate_symmetric_key()})
    app.dependency_overrides[get_session]=lambda:session
    app.dependency_overrides[get_settings]=lambda:settings
    try:
        client=TestClient(app)
        pair=client.post('/v1/vault/admin/pair',headers={'Authorization':'Bearer core-secret'}).json()
        device=client.post('/v1/vault/pair/redeem',json={'code':pair['code'],'label':'iPhone'}).json()
        headers={'Authorization':'Bearer '+device['token']}
        assert client.get('/v1/events',headers=headers).status_code==401
        assert client.post('/v1/vault/admin/pair',headers=headers).status_code==401
        assert client.get('/v1/vault/manifest',headers={'Authorization':'Bearer core-secret'}).status_code==401
        created=client.post('/v1/vault/operations',headers=headers,json={'operation_id':'create-test-note','kind':'create','path':'Daily.md','content':'private note'})
        assert created.status_code==200
        doc=created.json()['document_id']
        request={'operation_id':'update-test-note','kind':'update','document_id':doc,'base_revision':0,'content':'local edit'}
        conflict=client.post('/v1/vault/operations',headers=headers,json=request)
        assert conflict.status_code==409 and conflict.json()['status']=='conflict'
        assert client.post('/v1/vault/operations',headers=headers,json=request).json()==conflict.json()
        assert client.get('/v1/vault/conflicts/'+conflict.json()['conflict_id'],headers=headers).json()['local_operation']['content']=='local edit'
        invalid=client.post('/v1/vault/operations',headers=headers,json={'operation_id':'invalid-secret','kind':'invalid','private_prose':'must not echo'})
        assert invalid.status_code==422 and 'must not echo' not in invalid.text
        assert client.post('/v1/vault/admin/devices/'+device['device_id']+'/revoke',headers={'Authorization':'Bearer core-secret'}).status_code==200
        assert client.get('/v1/vault/manifest',headers=headers).status_code==401
    finally:
        app.dependency_overrides.clear()
