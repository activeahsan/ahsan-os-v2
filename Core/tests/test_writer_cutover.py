from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from ahsan_os.crypto import generate_keypair, generate_symmetric_key
from ahsan_os.obsidian import merge_generated_section
from ahsan_os.services.cloud_vault import Mutation, VaultError, mutate, owner_vault, read_document
from ahsan_os.services.vault_cutover import GeneratedMerge, preserved_merge, reconcile_generated
from ahsan_os.services.vault_processing import materialize_job
from ahsan_os.vault_models import VaultRevision


@pytest.fixture
def cloud(settings):
    private, public = generate_keypair()
    return settings.model_copy(update={'cloud_vault_enabled': True,
        'cloud_vault_materialization_enabled': True, 'cloud_vault_encryption_key': generate_symmetric_key(),
        'cloud_vault_private_key': private, 'cloud_vault_public_key': public})


def test_preserve_generated_union_without_replacing_remote_or_prose():
    body = 'My unchanged prose\n\n'
    remote = merge_generated_section(body, 'same', 'New cloud value')
    local = merge_generated_section(merge_generated_section(body, 'same', 'Old Windows value'), 'missing', 'Old recorded fact')
    merged, counts = preserved_merge(local, remote)
    assert merged.startswith(remote)
    assert 'New cloud value' in merged and 'Old Windows value' not in merged
    assert 'Old recorded fact' in merged
    assert counts == {'missing_blocks': 1, 'differing_existing_blocks_preserved': 1}


@pytest.mark.parametrize('local', ['Different user prose', '<!-- AHSAN_OS:START missing -->',
    '<!-- AHSAN_OS:END missing -->', merge_generated_section('Body', 'a', 'Text') * 2])
def test_unsafe_merge_stops(local):
    with pytest.raises(VaultError): preserved_merge(local, 'Body')


def test_preview_confirmation_replay_and_revision_gate(session, cloud):
    vault = owner_vault(session, cloud.user_id, cloud)
    remote = merge_generated_section('Body', 'old', 'Remote preserved')
    created = mutate(session, vault.vault_id, 'phone', Mutation(operation_id='created-note',
        kind='create', path='04 Daily/2026-10-14.md', content=remote), cloud)
    local = merge_generated_section(remote, 'missing', 'Old recorded fact')
    request = GeneratedMerge(operation_id='cutover-example', document_id=created['document_id'],
        base_revision=1, local_content=local)
    preview = reconcile_generated(session, cloud, request)
    assert preview['status'] == 'preview' and preview['missing_blocks'] == 1
    assert len(list(session.scalars(select(VaultRevision)))) == 1
    confirmed = request.model_copy(update={'confirmed': True})
    saved = reconcile_generated(session, cloud, confirmed); session.commit()
    assert saved['status'] == 'preserved_online' and saved['revision'] == 2
    assert reconcile_generated(session, cloud, confirmed) == saved
    assert read_document(session, vault.vault_id, created['document_id'], cloud)['content'].startswith(remote)
    with pytest.raises(VaultError, match='operation_id_reused'):
        reconcile_generated(session, cloud, confirmed.model_copy(update={'local_content':'different'}))
    with pytest.raises(VaultError, match='revision_changed'):
        reconcile_generated(session, cloud, confirmed.model_copy(update={'operation_id':'another-example'}))


def test_archived_or_other_owner_notes_cannot_be_reconciled(session, cloud):
    vault = owner_vault(session, cloud.user_id, cloud)
    created = mutate(session, vault.vault_id, 'phone', Mutation(operation_id='created-note',
        kind='create', path='note.md', content='Body'), cloud)
    request = GeneratedMerge(operation_id='cutover-example', document_id=created['document_id'],
        base_revision=1, local_content='Body', confirmed=True)
    with pytest.raises(VaultError, match='document_not_found'):
        reconcile_generated(session, cloud.model_copy(update={'user_id':'other'}), request)
    archived = mutate(session, vault.vault_id, 'phone', Mutation(operation_id='archive-note',
        kind='archive', document_id=created['document_id'], base_revision=1), cloud)
    with pytest.raises(VaultError, match='generated_target_archived'):
        reconcile_generated(session, cloud, request.model_copy(update={'base_revision': archived['revision']}))


def test_real_handoff_job_is_idempotent_and_not_personal_activity(session, cloud):
    from ahsan_os.models import Event, XPLedger
    job = SimpleNamespace(job_id='a0000000-0000-4000-8000-000000000001', user_id=cloud.user_id,
        job_type='cloud_writer_handoff', payload={'verified_at': datetime.now(timezone.utc).isoformat()})
    first = materialize_job(session, cloud, job); session.commit()
    assert first['status'] == 'saved_online'
    assert materialize_job(session, cloud, job) == first
    assert len(list(session.scalars(select(VaultRevision)))) == 1
    assert session.scalar(select(Event)) is None and session.scalar(select(XPLedger)) is None
    with pytest.raises(VaultError, match='delivery_owner_mismatch'):
        materialize_job(session, cloud, SimpleNamespace(**{**vars(job),'user_id':'other'}))
    with pytest.raises(VaultError, match='cloud_materialization_disabled'):
        materialize_job(session, cloud.model_copy(update={'cloud_vault_materialization_enabled':False}), job)


def test_handoff_api_owner_confirmation_flags_and_real_receipt(session, cloud):
    from fastapi.testclient import TestClient
    from ahsan_os import api
    from ahsan_os.database import get_session
    from ahsan_os.settings import get_settings
    from ahsan_os.models import ProjectionOutbox
    api.app.dependency_overrides[get_session] = lambda: session
    api.app.dependency_overrides[get_settings] = lambda: cloud
    try:
        client = TestClient(api.app)
        payload = {'operation_id':'cutover-real-record','confirmed':True}
        for auth in [None, 'Bearer sync-secret', 'Bearer forged-device-token']:
            assert client.post('/v1/vault/admin/writer-handoff', json=payload,
                headers={'Authorization':auth} if auth else {}).status_code == 401
        headers = {'Authorization':'Bearer core-secret'}
        assert client.post('/v1/vault/admin/writer-handoff', json={**payload,'confirmed':False},
                           headers=headers).status_code == 409
        disabled = cloud.model_copy(update={'cloud_vault_materialization_enabled':False})
        api.app.dependency_overrides[get_settings] = lambda: disabled
        assert client.post('/v1/vault/admin/writer-handoff', json=payload, headers=headers).status_code == 503
        api.app.dependency_overrides[get_settings] = lambda: cloud
        response = client.post('/v1/vault/admin/writer-handoff', json=payload, headers=headers)
        assert response.status_code == 200 and response.json()['status'] == 'queued'
        assert client.post('/v1/vault/admin/writer-handoff', json=payload, headers=headers).json() == response.json()
        job = session.get(ProjectionOutbox,response.json()['job_id'])
        assert client.get('/v1/vault/admin/writer-handoff/'+job.job_id,headers=headers).json()['online_receipt'] is None
        materialize_job(session,cloud,job); job.status='completed'; session.commit()
        status = client.get('/v1/vault/admin/writer-handoff/'+job.job_id,headers=headers).json()
        assert status['job_status']=='completed' and status['online_receipt']['status']=='saved_online'
        api.app.dependency_overrides[get_settings] = lambda: cloud.model_copy(update={'user_id':'other'})
        assert client.get('/v1/vault/admin/writer-handoff/'+job.job_id,headers=headers).status_code == 404
    finally:
        api.app.dependency_overrides.pop(get_settings,None)
        api.app.dependency_overrides.pop(get_session,None)
