from datetime import timedelta

from ahsan_os.crypto import generate_symmetric_key
from ahsan_os.models import ConnectionStatus, utc_now
from ahsan_os.services.cloud_vault import Mutation, mutate, owner_vault
from ahsan_os.services.connections import connection_snapshot, vault_readiness_snapshot
from ahsan_os.vault_models import VaultRevision
from sqlalchemy import func, select


def setup_vault(session, settings):
    settings.cloud_vault_enabled = True
    settings.cloud_vault_encryption_key = generate_symmetric_key()
    v = owner_vault(session, settings.user_id, settings)
    result = mutate(session, v.vault_id, 'fixture', Mutation(operation_id='readiness-fixture',
        kind='create', path='Notes/fixture.md', content='isolated fixture'), settings)
    session.commit()
    row = ConnectionStatus(integration='cloud_vault', status='configured',
        last_success_at=utc_now()-timedelta(days=10), details={}, manual_intervention_required=False)
    return v, row, result


def test_idle_vault_readable_without_faking_write_or_device_sync(session, settings):
    v, row, result = setup_vault(session, settings)
    old_write = row.last_success_at
    before = (v.sequence, v.stored_bytes, session.scalar(select(func.count()).select_from(VaultRevision)))
    snap = vault_readiness_snapshot(session, settings, connection_snapshot(row, settings))
    assert snap['status'] == 'healthy'
    assert snap['last_success_at'] == old_write.isoformat()
    assert snap['details']['storage_readable'] and snap['details']['latest_revision_checked']
    assert not snap['details']['device_sync_verified']
    assert before == (v.sequence, v.stored_bytes, session.scalar(select(func.count()).select_from(VaultRevision)))
    assert row.status == 'configured' and row.last_success_at == old_write


def test_bad_ciphertext_is_not_reported_healthy(session, settings):
    v, row, result = setup_vault(session, settings)
    session.scalar(select(VaultRevision)).ciphertext = b'corrupt-isolated-fixture'
    session.flush()
    snap = vault_readiness_snapshot(session, settings, connection_snapshot(row, settings))
    assert snap['status'] == 'error' and not snap['details']['storage_readable']


def test_quota_and_existing_failure_not_hidden(session, settings):
    v, row, result = setup_vault(session, settings)
    row.failure_category = 'generated_target_archived'
    row.status = 'error'
    row.manual_intervention_required = True
    snap = vault_readiness_snapshot(session, settings, connection_snapshot(row, settings))
    assert snap['status'] == 'error' and snap['failure_category'] == 'generated_target_archived'
    settings.cloud_vault_storage_limit_bytes = v.stored_bytes
    snap = vault_readiness_snapshot(session, settings, connection_snapshot(row, settings))
    assert snap['failure_category'] == 'vault_storage_limit_uploads_paused'


def test_no_cross_owner_read_and_disabled_vault(session, settings):
    v, row, result = setup_vault(session, settings)
    settings.user_id = 'unrelated-owner'
    snap = vault_readiness_snapshot(session, settings, connection_snapshot(row, settings))
    assert snap['failure_category'] == 'vault_not_provisioned'
    settings.cloud_vault_enabled = False
    snap = vault_readiness_snapshot(session, settings, connection_snapshot(row, settings))
    assert snap['failure_category'] == 'cloud_vault_disabled'
