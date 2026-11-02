"""Production-equivalent autoflush, exact private reads, no external providers."""
from datetime import timedelta
import hashlib
import pytest
from sqlalchemy import select,func
from ahsan_os.models import CoachAction,Event,XPLedger,Commitment,DailyPulse,PrivateMemoryDocument,utc_now
from ahsan_os.vault_models import VaultRevision
from ahsan_os.services import chatgpt_gateway as g,journals as j,private_memory as pm
from ahsan_os.services.connector_errors import ConnectorError
from ahsan_os.privacy import deterministic_privacy,private_journal_privacy
from test_conversational_notes import cloud

def preview(db,s,text='Original journal.',summary='Approved summary.',key='journal-repair-001'):
    return g.prepare(db,s,{'request_id':key,'items':[{'operation':'journal_save','parameters':{
        'on':'2026-10-20','text':text,'approved_summary':summary}}]})
def complete(db,s,p):return g.confirm(db,s,p['action_id'],p['fingerprint'])
def count(db,model):return db.scalar(select(func.count()).select_from(model))

@pytest.mark.parametrize('word',['porn','pornography','pornographic'])
def test_exact_components_in_production_autoflush_mode(session,cloud,word):
    session.autoflush=False
    original=('I reflected on '+word+' without graphic details.\n')+'A'*2982
    summary='Owner-approved reflection summary.\n'+'B'*2271
    p=preview(session,cloud,original,summary);session.commit()
    result=complete(session,cloud,p);session.commit();saved=result['result']['results'][0]
    identity=saved['journal_id'];session.expunge_all()
    assert saved['state']=='saved_online' and saved['device_state']=='download_not_verified'
    for component,expected in [('original',original),('summary',summary)]:
        r=g.read(session,cloud,'journal_read',{'journal_id':identity,'component':component})
        assert r['content']==expected and r['journal_date']=='2026-10-20' and r['revision']==1
    assert complete(session,cloud,p)['result']['results'][0]['journal_id']==identity
    assert count(session,VaultRevision)==2
    assert all(count(session,m)==0 for m in (Event,XPLedger,Commitment,DailyPulse))
    assert deterministic_privacy(original).value=='local_only'
    assert private_journal_privacy(original).value=='sensitive'
    assert word not in str(session.get(CoachAction,identity).proposal)

def test_summary_failure_rolls_back_original_registry_and_index(session,cloud,monkeypatch):
    session.autoflush=False;p=preview(session,cloud);session.commit()
    real=j.mutate
    def failing(db,*args,**kwargs):
        if args[2].content=='Approved summary.':raise RuntimeError('synthetic private failure')
        return real(db,*args,**kwargs)
    monkeypatch.setattr(j,'mutate',failing)
    with pytest.raises(RuntimeError):complete(session,cloud,p)
    session.rollback()
    assert count(session,VaultRevision)==0 and count(session,PrivateMemoryDocument)==0
    assert g.read(session,cloud,'journal_list',{})['journals']==[]
    assert g.receipt(session,cloud,p['action_id'])['state']=='proposed'

@pytest.mark.parametrize('text',['keep this local: pornography reflection','bank account 123 synthetic'])
def test_explicit_local_or_financial_restrictions_unchanged(session,cloud,text):
    with pytest.raises(ConnectorError,match='local storage'):preview(session,cloud,text)
    assert count(session,CoachAction)==0

def test_expiry_explained_without_mutating_old_preview(session,cloud):
    p=preview(session,cloud);r=session.get(CoachAction,p['action_id'])
    r.proposal={**r.proposal,'expires_at':(utc_now()-timedelta(seconds=1)).isoformat()};session.commit()
    with pytest.raises(ConnectorError) as e:complete(session,cloud,p)
    assert e.value.code=='preview_expired'
    receipt=g.receipt(session,cloud,p['action_id'])
    assert receipt['state']=='proposed' and receipt['approval_expired'] and receipt['confirmation_state']=='expired'

def test_full_legacy_search_result_readback_without_registration(session,cloud):
    content='Historical October 17 reflection on pornography.\n'+'Exact retained prose.\n'*1100
    identity='confirmed-save:'+'a'*32
    row,_=pm.upsert_private_document(session,cloud,document_id=identity,source='telegram',source_event_id='source-1',
        content=content,revision=1,document_type='telegram_memory',occurred_at=utc_now())
    session.commit();matches=pm.search_private_memory(session,cloud,query='Historical')
    assert matches['results'][0]['document_id']==identity
    actual=g.read(session,cloud,'vault_document_read',{'document_id':identity})
    assert actual['content']==content and actual['revision']==1
    assert actual['checksum']==hashlib.sha256(content.encode()).hexdigest()
    assert actual['storage_kind']=='private_memory' and not actual['registered_journal']
    assert actual['device_state']=='not_asserted' and count(session,VaultRevision)==0
    assert g.read(session,cloud,'journal_list',{})['journals']==[]
    for other in (cloud.model_copy(update={'user_id':'foreign'}),cloud):
        with pytest.raises(ConnectorError):g.read(session,other,'vault_document_read',{'document_id':identity,'revision':2})
    row.privacy_class='local_only';session.commit()
    with pytest.raises(ConnectorError):g.read(session,cloud,'vault_document_read',{'document_id':identity})

def test_api_errors_are_specific_and_do_not_expose_private_exception(session,cloud,monkeypatch):
    from fastapi.testclient import TestClient
    from ahsan_os.api import app
    from ahsan_os.database import get_session
    from ahsan_os.settings import get_settings
    cloud.chatgpt_connector_enabled=True
    app.dependency_overrides[get_session]=lambda:session;app.dependency_overrides[get_settings]=lambda:cloud
    try:
        with TestClient(app) as c:
            headers={'Authorization':'Bearer '+cloud.core_service_secret}
            q={'request_id':'restricted-journal-001','items':[{'operation':'journal_save','parameters':{'on':'2026-10-20','text':'keep this local'}}]}
            r=c.post('/v1/chatgpt/preview',headers=headers,json=q)
            assert r.status_code==409 and r.json()['detail']['code']=='journal_text_restricted'
            def fail(*a,**kw):raise RuntimeError('DO_NOT_EXPOSE_PRIVATE_PROSE')
            monkeypatch.setattr(g,'confirm',fail)
            r=c.post('/v1/chatgpt/confirm',headers=headers,json={'action_id':'0'*36,'fingerprint':'a'*64})
            assert r.status_code==500 and r.json()['detail']['code']=='internal_error'
            assert r.json()['detail']['transaction_state']=='rolled_back' and 'DO_NOT_EXPOSE' not in r.text
    finally:app.dependency_overrides.clear()

def test_failed_commit_is_uncertain_not_a_false_rollback_claim(session,cloud,monkeypatch):
    from fastapi.testclient import TestClient
    from ahsan_os.api import app
    from ahsan_os.database import get_session
    from ahsan_os.settings import get_settings
    from sqlalchemy.exc import OperationalError
    cloud.chatgpt_connector_enabled=True
    app.dependency_overrides[get_session]=lambda:session;app.dependency_overrides[get_settings]=lambda:cloud
    def fail():raise OperationalError('private SQL must not escape',{},Exception('lost acknowledgement'))
    monkeypatch.setattr(session,'commit',fail)
    try:
        with TestClient(app) as c:
            r=c.post('/v1/chatgpt/read',headers={'Authorization':'Bearer '+cloud.core_service_secret},json={'name':'journal_list','arguments':{}})
            assert r.status_code==503 and r.json()['detail']['code']=='outcome_uncertain'
            assert r.json()['detail']['transaction_state']=='uncertain' and 'private SQL' not in r.text
    finally:app.dependency_overrides.clear()
