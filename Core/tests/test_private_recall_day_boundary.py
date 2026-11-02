from datetime import date
from ahsan_os.crypto import generate_symmetric_key
from ahsan_os.services.private_memory import upsert_private_document,search_private_memory


def test_new_note_before_karachi_six_is_in_previous_operational_day(session,settings):
    settings=settings.model_copy(update={'private_recall_enabled':True,'private_index_encryption_key':generate_symmetric_key(),
        'operational_timezone':'Asia/Karachi','operational_day_cutoff_hour':6})
    for identifier,stamp in [('before','2026-10-09T00:59:59+00:00'),('at','2026-10-09T01:00:00+00:00')]:
        upsert_private_document(session,settings,document_id=identifier,source='obsidian',content='boundaryfixture '+identifier,occurred_at=stamp)
    session.commit()
    previous=search_private_memory(session,settings,query='boundaryfixture',date_from=date(2026,10,8),date_to=date(2026,10,8))
    current=search_private_memory(session,settings,query='boundaryfixture',date_from=date(2026,10,9),date_to=date(2026,10,9))
    assert [x['document_id'] for x in previous['results']]==['before']
    assert [x['document_id'] for x in current['results']]==['at']
