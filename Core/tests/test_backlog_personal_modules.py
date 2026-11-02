"""Real isolated persistence and typed gateway; no model/provider calls."""
import hashlib
from datetime import timedelta
import pytest
from sqlalchemy import select,func
from ahsan_os.models import CoachAction,Event,XPLedger,utc_now
from ahsan_os.vault_models import CloudVault,VaultRevision,JournalAttachment
from ahsan_os.services import chatgpt_gateway as g,personal_modules as m,journal_attachments as photos
from ahsan_os.services.cloud_vault import owner_vault,mutate,Mutation,VaultError
from ahsan_os.services.permissions import save_policy
from ahsan_os.services.journals import read_legacy
from test_conversational_notes import cloud
from test_postgres_repair import pg_engine


def change(session,s,op,p,key='personal-test-001'):
    preview=g.prepare(session,s,{'request_id':key,'items':[{'operation':op,'parameters':p}]})
    session.commit()
    result=g.confirm(session,s,preview['action_id'],preview['fingerprint']);session.commit()
    return result['result']['results'][0],preview


def book(session,s):
    return change(session,s,'learning_book',{'title':'Synthetic book','author':'Example'})[0]['record_id']


def journal(session,s):
    return change(session,s,'journal_save',{'on':'2026-10-17','text':'Synthetic exact original.'},'photo-journal-001')[0]['journal_id']


def test_reading_protocol_books_reviews_revision_history_and_retry(session,cloud):
    identity=book(session,cloud)
    result,p=change(session,cloud,'learning_session',{'book_id':identity,'on':'2026-10-17','position':'Book I, 12',
        'read':'Read the passage','recall':'Recalled without looking','relate':'Family example','respond':'Try one practice',
        'vocabulary':[{'word':'virtue','meaning':'A reported definition'}],'review_due':'2026-10-20'},'reading-session-001')
    assert g.confirm(session,cloud,p['action_id'],p['fingerprint'])['result']['results'][0]==result
    records=m.read(session,cloud,{'kind':'learning_session'})['records'];assert len(records)==1
    assert records[0]['on']=='2026-10-17' and records[0]['position']=='Book I, 12'
    change(session,cloud,'learning_review',{'session_id':result['record_id'],'on':'2026-10-18','recall':'Recall improved'},'reading-review-001')
    change(session,cloud,'learning_book',{'record_id':identity,'expected_revision':1,'title':'Synthetic book','position':'Book II'},'book-update-001')
    assert m.read(session,cloud,{'kind':'learning_book'})['records'][0]['revision']==2
    assert session.scalar(select(func.count()).select_from(CoachAction).where(CoachAction.action_type=='personal_record_revision'))==1
    assert session.scalar(select(func.count()).select_from(Event))==0
    assert session.scalar(select(func.count()).select_from(XPLedger))==0
    assert 'Synthetic book' not in str(session.get(CoachAction,identity).proposal)


def test_screen_time_one_day_correction_and_missing_fields(session,cloud):
    raw={'on':'2026-10-17','total_minutes':512,'pickups':155,'provenance':'self_reported','source_reference':'Owner report'}
    result,_=change(session,cloud,'screen_time',raw)
    with pytest.raises(ValueError,match='already exists'):
        change(session,cloud,'screen_time',raw,'screen-duplicate-001')
    session.rollback()
    change(session,cloud,'screen_time',{**raw,'total_minutes':500,'record_id':result['record_id'],'expected_revision':1},'screen-correct-001')
    row=m.read(session,cloud,{'kind':'screen_time'})['records'][0]
    assert row['total_minutes']==500 and row['revision']==2 and 'notifications' not in row
    assert session.scalar(select(func.count()).select_from(XPLedger))==0


@pytest.mark.parametrize('kind,p',[
    ('learning_book',{'title':'[local-only] secret'}),
    ('learning_book',{'title':'Book','record_id':'unknown','expected_revision':1}),
    ('screen_time',{'on':'2099-01-01','total_minutes':10,'provenance':'self_reported','source_reference':'Owner'}),
    ('screen_time',{'on':'2026-10-17','total_minutes':1441,'provenance':'self_reported','source_reference':'Owner'}),
    ('screen_time',{'on':'2026-10-17','total_minutes':True,'provenance':'self_reported','source_reference':'Owner'}),
    ('screen_time',{'on':'2026-10-17','total_minutes':10,'provenance':'automatic_apple_import','source_reference':'Owner'}),
    ('learning_session',{'book_id':'foreign','on':'2026-10-17','position':'I'}),
])
def test_personal_record_guards(session,cloud,kind,p):
    with pytest.raises(ValueError):g.prepare(session,cloud,{'request_id':'guard-test-001','items':[{'operation':kind,'parameters':p}]})


def test_foreign_owner_stale_revision_and_review_dates(session,cloud):
    identity=book(session,cloud)
    with pytest.raises(ValueError):m.read(session,cloud.model_copy(update={'user_id':'foreign'}),{'kind':'learning_book','record_id':identity})
    preview=g.prepare(session,cloud,{'request_id':'stale-book-001','items':[{'operation':'learning_book','parameters':{'record_id':identity,'expected_revision':1,'title':'Change'}}]})
    change(session,cloud,'learning_book',{'record_id':identity,'expected_revision':1,'title':'Other'},'intervening-001')
    with pytest.raises(ValueError,match='revision changed'):g.confirm(session,cloud,preview['action_id'],preview['fingerprint'])
    with pytest.raises(ValueError):m.validate(session,cloud,'learning_session',{'book_id':identity,'on':'2026-10-17','position':'I','review_due':'2026-10-16'})


def test_legacy_passage_edit_preserves_neighbours_and_prior_revision(session,cloud):
    vault=owner_vault(session,cloud.user_id,cloud)
    original='Earlier entry\nTransport 860; food 750; brother transfer 2000. Total 3610.\nLater entry'
    document=mutate(session,vault.vault_id,'test',Mutation(operation_id='legacy-note-001',kind='create',path='07 Insights/Legacy.md',content=original),cloud)
    session.commit()
    result,p=change(session,cloud,'note_edit',{'document_id':document['document_id'],'expected_revision':1,
        'find':'brother transfer 2000','replace':'transfer to brother 2000 (not an expense)'})
    assert result['state']=='saved_online'
    assert read_legacy(session,cloud,document['document_id'],1)['content']==original
    assert read_legacy(session,cloud,document['document_id'])['content'].startswith('Earlier entry\n')
    assert read_legacy(session,cloud,document['document_id'])['content'].endswith('\nLater entry')
    assert g.confirm(session,cloud,p['action_id'],p['fingerprint'])['state']=='completed'
    assert session.scalar(select(func.count()).select_from(VaultRevision))==2
    assert session.scalar(select(func.count()).select_from(XPLedger))==0


def photo_reservation(session,s):
    jid=journal(session,s);raw=b'\x89PNG\r\n\x1a\nsynthetic photo bytes'
    p={'journal_id':jid,'filename':'private-photo.png','media_type':'image/png','byte_count':len(raw),'sha256':hashlib.sha256(raw).hexdigest()}
    result,preview=change(session,s,'attachment_reserve',p,'reserve-photo-001')
    return jid,raw,p,result,preview


def test_attachment_exact_encryption_retry_quota_and_download(session,cloud):
    jid,raw,p,result,preview=photo_reservation(session,cloud)
    assert result['state']=='awaiting_upload'
    identity=result['attachment_id'];token=result['upload_token']
    with pytest.raises(ValueError):photos.download(session,cloud,identity)
    receipt=photos.upload(session,cloud,identity,token,raw);session.commit()
    assert receipt['state']=='saved_online' and receipt['device_state']=='photo_sync_not_supported'
    quota=session.scalar(select(CloudVault)).stored_bytes
    assert photos.upload(session,cloud,identity,token,raw)==receipt;session.commit()
    assert session.scalar(select(CloudVault)).stored_bytes==quota
    assert photos.download(session,cloud,identity)[0]==raw
    assert len(photos.listing(session,cloud,jid)['attachments'])==1
    stored=session.get(JournalAttachment,identity)
    assert raw not in stored.ciphertext and b'private-photo.png' not in stored.metadata_ciphertext
    assert 'upload_token' not in photos.listing(session,cloud,jid)['attachments'][0]
    assert g.confirm(session,cloud,preview['action_id'],preview['fingerprint'])['result']['results'][0]==result
    assert session.scalar(select(func.count()).select_from(XPLedger))==0


@pytest.mark.parametrize('failure',['wrong_token','wrong_bytes','foreign','expired','revoked','quota'])
def test_attachment_failures_do_not_claim_saved(session,cloud,failure):
    jid,raw,p,result,_=photo_reservation(session,cloud)
    identity=result['attachment_id'];token=result['upload_token'];s=cloud
    if failure=='wrong_token':token='wrong'
    if failure=='wrong_bytes':raw+=b'changed'
    if failure=='foreign':s=cloud.model_copy(update={'user_id':'foreign'})
    if failure=='expired':session.get(JournalAttachment,identity).expires_at=utc_now()-timedelta(seconds=1);session.commit()
    if failure=='revoked':save_policy(session,cloud,{'note_changes':False},1);session.commit()
    if failure=='quota':s=cloud.model_copy(update={'cloud_vault_storage_limit_bytes':1})
    with pytest.raises((ValueError,VaultError)):photos.upload(session,s,identity,token,raw)
    session.rollback()
    assert session.get(JournalAttachment,identity).state=='awaiting_upload'


def test_expired_attachment_can_be_explicitly_reserved_again_without_duplicate(session,cloud):
    _,raw,p,result,_=photo_reservation(session,cloud)
    row=session.get(JournalAttachment,result['attachment_id']);row.expires_at=utc_now()-timedelta(seconds=1);session.commit()
    renewal,_=change(session,cloud,'attachment_reserve',p,'renew-photo-001')
    assert renewal['attachment_id']==result['attachment_id'] and renewal['upload_token']!=result['upload_token']
    assert photos.upload(session,cloud,renewal['attachment_id'],renewal['upload_token'],raw)['state']=='saved_online'


def test_new_explicit_reservation_recovers_lost_session_and_invalidates_old_token(session,cloud):
    _,raw,p,result,old_preview=photo_reservation(session,cloud)
    before=session.scalar(select(CloudVault)).stored_bytes
    renewal,new_preview=change(session,cloud,'attachment_reserve',p,'renew-active-001')
    assert renewal['attachment_id']==result['attachment_id']
    assert session.scalar(select(CloudVault)).stored_bytes==before
    assert g.confirm(session,cloud,old_preview['action_id'],old_preview['fingerprint'])['result']['results'][0]==result
    with pytest.raises(ValueError):photos.upload(session,cloud,result['attachment_id'],result['upload_token'],raw)
    session.rollback()
    assert photos.upload(session,cloud,renewal['attachment_id'],renewal['upload_token'],raw)['state']=='saved_online'


def test_batch_rollback_retains_no_partial_personal_record(session,cloud):
    identity=book(session,cloud)
    p=g.prepare(session,cloud,{'request_id':'atomic-modules-001','items':[
        {'operation':'screen_time','parameters':{'on':'2026-10-17','total_minutes':512,'provenance':'self_reported','source_reference':'Owner'}},
        {'operation':'learning_book','parameters':{'record_id':identity,'expected_revision':1,'title':'Changed'}}]})
    change(session,cloud,'learning_book',{'record_id':identity,'expected_revision':1,'title':'Intervening'},'intervening-book-001')
    with pytest.raises(ValueError):g.confirm(session,cloud,p['action_id'],p['fingerprint'])
    session.rollback()
    assert m.read(session,cloud,{'kind':'screen_time'})['records']==[]


def test_actual_http_upload_readback_owner_and_quota_errors(session,cloud):
    from fastapi.testclient import TestClient
    from ahsan_os.api import app,get_settings,get_session
    cloud.chatgpt_connector_enabled=True
    _,raw,_,result,_=photo_reservation(session,cloud)
    path='/v1/journal-attachments/'+result['attachment_id']+'/content'
    app.dependency_overrides[get_settings]=lambda:cloud
    app.dependency_overrides[get_session]=lambda:session
    client=TestClient(app);headers={'Authorization':'Bearer '+cloud.core_service_secret,'X-Upload-Token':result['upload_token']}
    try:
        assert client.get(path).status_code==401
        assert client.post(path,headers={**headers,'X-Upload-Token':'wrong'},content=raw).status_code==409
        old=cloud.cloud_vault_storage_limit_bytes;cloud.cloud_vault_storage_limit_bytes=1
        assert client.post(path,headers=headers,content=raw).status_code==413
        cloud.cloud_vault_storage_limit_bytes=old
        response=client.post(path,headers=headers,content=raw)
        assert response.status_code==200 and response.json()['state']=='saved_online'
        actual=client.get(path,headers=headers)
        assert actual.content==raw and actual.headers['X-Content-Type-Options']=='nosniff'
        assert 'attachment;' in actual.headers['Content-Disposition']
        assert client.post('/v1/chatgpt/read',headers=headers,json={'name':'personal_records','arguments':{'kind':'screen_time'}}).status_code==200
    finally:
        app.dependency_overrides.clear();client.close()


def test_private_personal_record_pagination_and_journal_listing(session,cloud):
    ids=[]
    for index in range(3):ids.append(change(session,cloud,'learning_book',{'title':'Synthetic '+str(index)},'book-page-'+str(index))[0]['record_id'])
    first=m.read(session,cloud,{'kind':'learning_book','limit':2})
    second=m.read(session,cloud,{'kind':'learning_book','limit':2,'before':first['next_before']})
    assert len(first['records'])==2 and len(second['records'])==1
    assert {r['record_id'] for r in first['records']+second['records']}==set(ids)
    jid=journal(session,cloud)
    assert g.read(session,cloud,'journal_list',{})['journals'][0]['journal_id']==jid


def test_attachment_in_backup_is_independently_restorable(session,cloud):
    from ahsan_os.services.cloud_backup import snapshot,pack,restore_isolated
    _,raw,_,result,_=photo_reservation(session,cloud)
    photos.upload(session,cloud,result['attachment_id'],result['upload_token'],raw);session.commit()
    data=snapshot(session.get_bind());payload=pack(data,cloud.cloud_vault_encryption_key)
    assert raw not in payload
    restored=restore_isolated(payload,cloud.cloud_vault_encryption_key)
    assert restored['verified_tables']>=1


def test_postgres_same_day_screen_time_and_attachment_upload_serialize(pg_engine,cloud):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy.orm import Session
    barrier=Barrier(2)
    def worker(index):
        with Session(pg_engine) as db:
            barrier.wait()
            try:
                result=m.save(db,cloud,'screen_time',{'on':'2026-10-17','total_minutes':500,'provenance':'self_reported','source_reference':'Synthetic owner'},'concurrent-'+str(index))
                db.commit();return result['record_id']
            except ValueError:
                db.rollback();return None
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(worker,range(2)))
    assert sum(r is not None for r in results)==1
    with Session(pg_engine) as db:
        _,raw,_,reservation,_=photo_reservation(db,cloud)
        before=db.scalar(select(CloudVault)).stored_bytes
    barrier=Barrier(2)
    def upload_worker(_):
        with Session(pg_engine) as db:
            barrier.wait();result=photos.upload(db,cloud,reservation['attachment_id'],reservation['upload_token'],raw);db.commit();return result
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(upload_worker,range(2)))
    assert results[0]==results[1]
    with Session(pg_engine) as db:
        row=db.get(JournalAttachment,reservation['attachment_id'])
        assert db.scalar(select(CloudVault)).stored_bytes==before+len(row.ciphertext)
        assert db.scalar(select(func.count()).select_from(JournalAttachment))==1


def test_postgres_attachment_migration_additive_and_idempotent(pg_engine,cloud,monkeypatch):
    from sqlalchemy import inspect,text
    from sqlalchemy.orm import Session
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from ahsan_os.services.owner_lock import lock_owner
    from pathlib import Path
    import importlib.util
    # This engine is the fixture's newly generated isolated schema, not public.
    with Session(pg_engine) as db:
        lock_owner(db,cloud.user_id);db.commit()
    JournalAttachment.__table__.drop(pg_engine)
    before=set(inspect(pg_engine).get_table_names())
    path=Path(__file__).resolve().parents[1]/'alembic/versions/0014_journal_attachments.py'
    spec=importlib.util.spec_from_file_location('synthetic_attachment_migration',path)
    migration=importlib.util.module_from_spec(spec);spec.loader.exec_module(migration)
    assert migration.down_revision=='0013_time_policy'
    with pg_engine.begin() as connection:
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(connection)))
        migration.upgrade();migration.upgrade();migration.downgrade()
        assert connection.execute(text('SELECT count(*) FROM profiles')).scalar()==1
    assert set(inspect(pg_engine).get_table_names())==before|{'journal_attachments'}
