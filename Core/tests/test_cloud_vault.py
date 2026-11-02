import json
import pytest
from sqlalchemy import select
from ahsan_os.crypto import generate_symmetric_key
from ahsan_os.services.cloud_vault import (Mutation, VaultError, owner_vault, mutate,
    changes, read_document, new_pairing, redeem_pairing, authenticate_device, inspect_conflict)
from ahsan_os.vault_models import VaultDocument, VaultRevision, VaultOperation, VaultDevice, VaultPairing
from datetime import timedelta


@pytest.fixture()
def vault_settings(settings):
    return settings.model_copy(update={'cloud_vault_enabled': True, 'cloud_vault_encryption_key': generate_symmetric_key()})


def create(session, settings, content='my private prose', path='04 Daily/2026-10-09.md', operation_id='create-note-1'):
    v = owner_vault(session, settings.user_id, settings)
    result = mutate(session, v.vault_id, 'device-a', Mutation(operation_id=operation_id, kind='create', path=path, content=content), settings)
    session.commit()
    return v, result


def test_encrypted_storage_receipts_and_retry(session, vault_settings):
    v, result = create(session, vault_settings)
    repeat = mutate(session, v.vault_id, 'device-a', Mutation(operation_id='create-note-1', kind='create', path='04 Daily/2026-10-09.md', content='my private prose'), vault_settings)
    assert result == repeat
    row = session.scalar(select(VaultRevision))
    assert b'my private prose' not in row.ciphertext
    assert '2026-10-09' not in session.scalar(select(VaultDocument)).path_hmac
    assert 'my private prose' not in json.dumps(session.scalar(select(VaultOperation)).result)
    assert read_document(session, v.vault_id, result['document_id'], vault_settings)['content'] == 'my private prose'
    with pytest.raises(VaultError, match='operation_id_reused'):
        mutate(session, v.vault_id, 'device-a', Mutation(operation_id='create-note-1', kind='create', path='04 Daily/2026-10-09.md', content='changed'), vault_settings)


@pytest.mark.parametrize('path', ['../secret.md', '/bad.md', '.obsidian/test.md', 'a\\b.md', 'a/../b.md', 'file.txt', 'CON.md', 'a//b.md', 'a/secret:.md', 'a/.hidden/b.md'])
def test_paths_rejected(path, session, vault_settings):
    with pytest.raises(VaultError, match='unsupported_note_path'):
        create(session, vault_settings, path=path)


def test_conflicts_preserve_base_local_remote_and_resolve(session, vault_settings):
    v, r = create(session, vault_settings, content='base')
    remote = mutate(session, v.vault_id, 'device-b', Mutation(operation_id='remote-edit-1', kind='update', document_id=r['document_id'], base_revision=1, content='remote'), vault_settings)
    conflict = mutate(session, v.vault_id, 'device-a', Mutation(operation_id='local-edit-1', kind='update', document_id=r['document_id'], base_revision=1, content='local'), vault_settings)
    session.commit()
    assert conflict['status'] == 'conflict'
    detail = inspect_conflict(session, v.vault_id, conflict['conflict_id'], vault_settings)
    assert detail['base']['content'] == 'base'
    assert detail['remote']['content'] == 'remote'
    assert detail['local_operation']['content'] == 'local'
    resolved = mutate(session, v.vault_id, 'device-a', Mutation(operation_id='resolve-edit-1', kind='resolve', document_id=r['document_id'], base_revision=remote['revision'], content='merged', conflict_id=conflict['conflict_id'], resolution='merged', confirmed=True), vault_settings)
    session.commit()
    assert resolved['revision'] == 3
    assert inspect_conflict(session, v.vault_id, conflict['conflict_id'], vault_settings)['resolved']


def test_rename_archive_restore_identity_and_initial_device_no_deletes(session, vault_settings):
    v, r = create(session, vault_settings)
    for revision, kind, extra in [(1,'rename',{'path':'04 Daily/renamed.md'}), (2,'archive',{}), (3,'restore',{})]:
        result = mutate(session, v.vault_id, 'device-a', Mutation(operation_id=f'operation-{revision}',kind=kind,document_id=r['document_id'],base_revision=revision,**extra),vault_settings)
        assert result['document_id'] == r['document_id']
    session.commit()
    listing = changes(session, v.vault_id, 0, vault_settings)
    assert len(listing['documents']) == 1
    assert listing['documents'][0]['path'] == '04 Daily/renamed.md'
    assert not listing['documents'][0]['archived']
    assert read_document(session, v.vault_id, r['document_id'], vault_settings, 1)['path'] == '04 Daily/2026-10-09.md'


def test_scoped_one_use_pairing_and_revocation(session, vault_settings):
    pair = new_pairing(session, 'owner', vault_settings)
    identity = redeem_pairing(session, pair['code'], 'iPhone', vault_settings)
    session.commit()
    device = authenticate_device(session, 'Bearer ' + identity['token'], vault_settings)
    assert device.vault_id == identity['vault_id']
    with pytest.raises(VaultError, match='pairing_code_invalid'):
        redeem_pairing(session, pair['code'], 'again', vault_settings)
    device.revoked_at = device.created_at
    session.flush()
    with pytest.raises(VaultError, match='device_authorization'):
        authenticate_device(session, 'Bearer ' + identity['token'], vault_settings)
    with pytest.raises(VaultError, match='device_authorization'):
        authenticate_device(session, 'Bearer core-secret', vault_settings)


def test_expiry_and_cross_owner(session, vault_settings):
    pair = new_pairing(session, 'owner', vault_settings)
    row = session.scalar(select(VaultPairing))
    row.expires_at -= timedelta(minutes=11)
    session.flush()
    with pytest.raises(VaultError, match='pairing_code_invalid'):
        redeem_pairing(session, pair['code'], 'phone', vault_settings)
    v, r = create(session, vault_settings)
    other = owner_vault(session, 'another-owner', vault_settings)
    with pytest.raises(VaultError, match='document_not_found'):
        read_document(session, other.vault_id, r['document_id'], vault_settings)


def test_quota_and_note_limits_do_not_delete_existing_data(session, vault_settings):
    v, r = create(session, vault_settings)
    restricted = vault_settings.model_copy(update={'cloud_vault_storage_limit_bytes': v.stored_bytes})
    with pytest.raises(VaultError, match='uploads_paused'):
        mutate(session, v.vault_id, 'device-a', Mutation(operation_id='over-quota',kind='update',document_id=r['document_id'],base_revision=1,content='new'),restricted)
    assert read_document(session,v.vault_id,r['document_id'],vault_settings)['revision'] == 1
    restricted = vault_settings.model_copy(update={'cloud_vault_note_limit_bytes': 2})
    with pytest.raises(VaultError, match='note_size_limit'):
        mutate(session, v.vault_id, 'device-a', Mutation(operation_id='note-too-large',kind='update',document_id=r['document_id'],base_revision=1,content='new'),restricted)


def test_cursor_pagination(session, vault_settings):
    v, _ = create(session,vault_settings)
    create(session,vault_settings,path='other.md',operation_id='create-note-2')
    first = changes(session,v.vault_id,0,vault_settings,1)
    assert first['has_more'] and first['cursor'] == 1
    second = changes(session,v.vault_id,first['cursor'],vault_settings,1)
    assert not second['has_more'] and second['cursor'] == 2
