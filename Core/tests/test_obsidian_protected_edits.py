import pytest
from sqlalchemy import select
from ahsan_os.crypto import generate_symmetric_key
from ahsan_os.services.cloud_vault import owner_vault,mutate,Mutation,VaultError,read_document
from ahsan_os.vault_models import VaultDocument


def create(session,s,path,source):
    s.cloud_vault_enabled=True;s.cloud_vault_encryption_key=generate_symmetric_key()
    v=owner_vault(session,s.user_id,s)
    r=mutate(session,v.vault_id,'core',Mutation(operation_id='protected-fixture',kind='create',path=path,content='Exact source'),s,source=source)
    session.commit()
    return v,r


@pytest.mark.parametrize('path,source', [('06 Reviews/Published/weekly.md','cloud_generated'),('Finance/Ledger.md','migration'),('05 Evidence/raw.md','migration')])
def test_protected_not_overwritten_by_device(session,settings,path,source):
    v,r=create(session,settings,path,source)
    with pytest.raises(VaultError,match='read_only'):
        mutate(session,v.vault_id,'device',Mutation(operation_id='device-change-1',kind='update',document_id=r['document_id'],base_revision=1,content='Attempt'),settings)
    assert read_document(session,v.vault_id,r['document_id'],settings)['content']=='Exact source'


def test_journal_requires_exact_confirm_preserves_revisions(session,settings):
    v,r=create(session,settings,'07 Insights/Journals/2026-10-20/journal-original.md','owner_journal')
    raw=dict(operation_id='device-journal-edit',kind='update',document_id=r['document_id'],base_revision=1,content='Approved revision')
    with pytest.raises(VaultError,match='confirmation_required'):mutate(session,v.vault_id,'device',Mutation(**raw),settings)
    new=mutate(session,v.vault_id,'device',Mutation(**raw,confirmed=True),settings);session.commit()
    assert new['revision']==2
    assert read_document(session,v.vault_id,r['document_id'],settings,1)['content']=='Exact source'
    assert mutate(session,v.vault_id,'device',Mutation(**raw,confirmed=True),settings)==new


def test_generic_connector_note_edit_cannot_bypass_report_protection(session,settings):
    from ahsan_os.services.journals import validate_legacy_edit
    v,r=create(session,settings,'06 Reviews/Published/weekly.md','cloud_generated')
    with pytest.raises(ValueError,match='Protected'):
        validate_legacy_edit(session,settings,{'document_id':r['document_id'],'expected_revision':1,'find':'Exact source','replace':'Attempted rewrite'})
