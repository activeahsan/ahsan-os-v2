import json
from datetime import datetime, timedelta, timezone
import pytest
from sqlalchemy import select
from ahsan_os.crypto import generate_keypair, generate_symmetric_key, seal
from ahsan_os.models import EncryptedEnvelope
from ahsan_os.vault_models import VaultDocument, VaultRevision, VaultMaterialization
from ahsan_os.services.cloud_vault import owner_vault, mutate, Mutation, read_document
from ahsan_os.services.vault_processing import materialize, materialize_job, index_cloud_document
from ahsan_os.services.sync import pull_for_windows, acknowledge_windows_delivery
from ahsan_os.schemas import SyncAck
from ahsan_os.obsidian import envelope_section, merge_generated_section
from ahsan_os.services.cloud_backup import snapshot, pack, restore_isolated


@pytest.fixture()
def cloud(settings):
    private, public = generate_keypair()
    return settings.model_copy(update={'cloud_vault_enabled':True,'cloud_vault_materialization_enabled':True,
        'cloud_vault_encryption_key':generate_symmetric_key(),'cloud_vault_private_key':private,'cloud_vault_public_key':public,
        'private_recall_enabled':True,'private_index_encryption_key':generate_symmetric_key()})


def test_materialization_preserves_prose_and_is_idempotent(session,cloud):
    v=owner_vault(session,cloud.user_id,cloud)
    original='My ordinary private prose\n'
    created=mutate(session,v.vault_id,'phone',Mutation(operation_id='create-daily',kind='create',path='04 Daily/2026-10-09.md',content=original),cloud)
    sections=[('04 Daily/2026-10-09.md','core-event-1','Event text with \\backslashes')]
    result=materialize(session,cloud,'event:1',sections)
    session.commit()
    assert read_document(session,v.vault_id,created['document_id'],cloud)['content'].startswith(original)
    assert materialize(session,cloud,'event:1',sections)==result
    assert len(list(session.scalars(select(VaultRevision))))==2


def test_cloud_envelope_not_delivered_or_acknowledged_by_windows(session,cloud):
    raw=json.dumps({'obsidian_write':{'text':'exact secret note','action_id':'abc'}}).encode()
    encrypted,checksum=seal(raw,cloud.cloud_vault_public_key)
    env=EncryptedEnvelope(user_id=cloud.user_id,source='telegram_obsidian_write',source_event_id='save:1',ciphertext=encrypted,
        checksum=checksum,recipient_type='cloud',key_id=cloud.cloud_vault_key_id,status='awaiting_windows',expires_at=datetime.now(timezone.utc)+timedelta(days=30))
    session.add(env);session.commit()
    assert pull_for_windows(session,settings=cloud)['envelopes']==[]
    assert acknowledge_windows_delivery(session,SyncAck(worker_id='windows',envelope_ids=[env.envelope_id]),settings=cloud)['envelopes_deleted']==0
    class Job: payload={'envelope_id':env.envelope_id}
    receipt=materialize_job(session,cloud,Job());session.commit()
    assert receipt['status']=='saved_online' and session.get(EncryptedEnvelope,env.envelope_id) is None
    assert session.scalar(select(VaultMaterialization)) is not None
    doc=session.scalar(select(VaultDocument))
    assert 'exact secret note' in read_document(session,doc.vault_id,doc.document_id,cloud)['content']


def test_generated_imported_notes_are_not_indexed(session,cloud):
    from ahsan_os.models import PrivateMemoryDocument
    v=owner_vault(session,cloud.user_id,cloud)
    for i,(path,content) in enumerate([('04 Daily/test.md','Personal journal'),('Imported/reference.md','Article'),
        ('06 Reviews/generated.md','---\ngenerated: true\n---\nGenerated text'),('04 Daily/blocks.md',merge_generated_section('','event','Generated secret'))]):
        receipt=mutate(session,v.vault_id,'phone',Mutation(operation_id=f'create-note-{i}',kind='create',path=path,content=content),cloud)
        index_cloud_document(session,cloud,session.get(VaultDocument,receipt['document_id']))
    session.commit()
    memories=list(session.scalars(select(PrivateMemoryDocument)))
    assert len(memories)==1


def test_encrypted_backup_roundtrip_restores_notes_and_receipts(session,cloud):
    materialize(session,cloud,'event:1',[('04 Daily/day.md','event-1','Sensitive content')]);session.commit()
    data=snapshot(session.get_bind());key=generate_symmetric_key();payload=pack(data,key)
    assert b'Sensitive content' not in payload and b'04 Daily/day.md' not in payload
    verified=restore_isolated(payload,key)
    assert verified['verified_rows']>=4
    with pytest.raises(Exception):restore_isolated(payload,generate_symmetric_key())
