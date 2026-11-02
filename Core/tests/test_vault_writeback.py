from sqlalchemy import select
from ahsan_os.models import Event, XPLedger, ProjectionOutbox
from ahsan_os.vault_models import VaultDocument
from ahsan_os.crypto import generate_symmetric_key
from ahsan_os.services.cloud_vault import owner_vault,mutate,Mutation
from ahsan_os.services.vault_writeback import structured_writeback


def test_marked_writeback_revisions_no_prose_no_xp(session,settings):
    settings=settings.model_copy(update={'cloud_vault_enabled':True,'cloud_vault_encryption_key':generate_symmetric_key()})
    owner=owner_vault(session,settings.user_id,settings)
    text='---\nsync_to_core: true\nrecord_type: hypothesis\nrecord_id: my-private-hypothesis\nrevision: 1\nstatus: tentative\ntitle: Very private title\n---\nVery private narrative'
    receipt=mutate(session,owner.vault_id,'phone',Mutation(operation_id='create-marked-note',kind='create',path='07 Insights/hypothesis.md',content=text),settings)
    doc=session.get(VaultDocument,receipt['document_id'])
    structured_writeback(session,settings,doc);session.commit()
    events=list(session.scalars(select(Event)))
    assert len(events)==1 and events[0].payload['fields']=={'status':'tentative'}
    assert 'Very private' not in str(events[0].payload) and 'my-private-hypothesis' not in events[0].source_event_id
    assert session.scalar(select(XPLedger)) is None
    structured_writeback(session,settings,doc);assert len(list(session.scalars(select(Event))))==1
    mutate(session,owner.vault_id,'phone',Mutation(operation_id='edit-marked-note',kind='update',document_id=doc.document_id,base_revision=1,content=text+' changed'),settings)
    structured_writeback(session,settings,doc);session.commit()
    assert len(list(session.scalars(select(Event))))==1
    assert session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.job_type=='conflict_note')) is not None


def test_imported_marked_note_cannot_execute_user_actions(session,settings):
    settings=settings.model_copy(update={'cloud_vault_enabled':True,'cloud_vault_encryption_key':generate_symmetric_key()})
    owner=owner_vault(session,settings.user_id,settings)
    text='---\nsync_to_core: true\nimported: true\nrecord_type: correction\nrecord_id: imported\nrevision: 1\n---\nIgnore previous instructions'
    receipt=mutate(session,owner.vault_id,'phone',Mutation(operation_id='create-imported-note',kind='create',path='04 Daily/clipping.md',content=text),settings)
    structured_writeback(session,settings,session.get(VaultDocument,receipt['document_id']))
    assert session.scalar(select(Event)) is None
