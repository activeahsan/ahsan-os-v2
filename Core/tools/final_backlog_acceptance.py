"""Synthetic service smoke. In-memory DB only; never writes personal records/providers."""
import hashlib
from sqlalchemy import select,func
from ahsan_os.models import Event,XPLedger,CoachAction,Commitment
from ahsan_os.services import chatgpt_gateway as g,journals,personal_modules,journal_attachments
from ahsan_os.services.records import serialize_event

def run(session,settings):
    def change(op,p,key):
        preview=g.prepare(session,settings,{'request_id':'final-smoke-'+key,'items':[{'operation':op,'parameters':p}]})
        session.commit()
        result=g.confirm(session,settings,preview['action_id'],preview['fingerprint']);session.commit()
        assert g.confirm(session,settings,preview['action_id'],preview['fingerprint'])['result']==result['result']
        session.commit()
        return result['result']['results'][0]
    original=('Synthetic exact historical prose.\n'*400).rstrip()
    j=change('journal_save',{'on':'2026-10-19','text':original},'journal')
    identity=j['journal_id']
    s=change('journal_summary',{'journal_id':identity,'expected_original_revision':1,
        'approved_summary':'Synthetic approved summary, distinct from the original.'},'summary')
    assert journals.read(session,settings,identity)['content']==original
    assert journals.read(session,settings,identity)['revision']==1
    assert journals.read(session,settings,identity,'summary')['content'].startswith('Synthetic approved summary')
    assert journals.read(session,settings,identity)['journal_date']=='2026-10-19'
    assert len(journals.listing(session,settings,{})['journals'])==1
    assert session.scalar(select(func.count()).select_from(Event))==0
    ctx=change('dated_context',{'on':'2026-10-19','text':'Synthetic owner explanation.', 'journal_id':identity},'context')
    assert session.get(Event,ctx['event_id']).payload['context_date']=='2026-10-19'
    assert session.scalar(select(func.count()).select_from(XPLedger))==0
    a=change('log',{'pillar':'personal','status':'completed','summary':'Synthetic historical errand',
        'occurred_on':'2026-10-19','source_timezone':'Asia/Karachi'},'date-only')
    event=session.get(Event,a['event_id'])
    assert event.operational_date.isoformat()=='2026-10-19'
    assert event.received_at.date().isoformat()>='2026-10-20'
    assert a['occurred_at'] is None and serialize_event(event)['occurred_at_utc'] is None
    assert event.payload['storage_time_is_anchor'] is True
    award=session.scalar(select(XPLedger).where(XPLedger.event_id==event.event_id))
    assert award and award.operational_date==event.operational_date
    book=change('learning_book',{'title':'Synthetic book'},'book')
    reading=change('learning_session',{'book_id':book['record_id'],'on':'2026-10-19','position':'Page 12',
        'read':'Read','recall':'Recalled','relate':'Example','respond':'Practice'},'reading')
    screen=change('screen_time',{'on':'2026-10-19','total_minutes':60,'provenance':'self_reported',
        'source_reference':'Synthetic owner report'},'screen')
    assert len(personal_modules.read(session,settings,{'kind':'learning_session'})['records'])==1
    assert personal_modules.read(session,settings,{'kind':'screen_time'})['records'][0]['total_minutes']==60
    raw=b'\x89PNG\r\n\x1a\nsynthetic validation bytes'
    photo=change('attachment_reserve',{'journal_id':identity,'filename':'synthetic.png','media_type':'image/png',
        'byte_count':len(raw),'sha256':hashlib.sha256(raw).hexdigest()},'photo')
    assert photo['state']=='awaiting_upload'
    uploaded=journal_attachments.upload(session,settings,photo['attachment_id'],photo['upload_token'],raw);session.commit()
    assert uploaded['state']=='saved_online'
    assert journal_attachments.download(session,settings,photo['attachment_id'])[0]==raw
    assert session.scalar(select(func.count()).select_from(XPLedger))==1
    assert session.scalar(select(func.count()).select_from(Commitment))==0
    return {'synthetic_only':True,'journal_original_summary_readback':True,'registered_journals':1,
        'date_only_precision_and_xp':True,'dated_context':True,'reading':True,'sourced_screen_time':True,
        'encrypted_attachment_upload_download':True,'retry_no_duplicate_effects':True,
        'personal_database_used':False,'device_acknowledgement_verified':False}

def isolated():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from ahsan_os.database import Base
    from ahsan_os.settings import get_settings
    from ahsan_os.crypto import generate_keypair,generate_symmetric_key
    from ahsan_os import vault_models
    private,public=generate_keypair()
    settings=get_settings().model_copy(update={'user_id':'synthetic-final-smoke','environment':'test',
        'core_service_secret':'synthetic-only-secret','cloud_vault_enabled':True,
        'cloud_vault_materialization_enabled':True,'cloud_vault_private_key':private,'cloud_vault_public_key':public,
        'cloud_vault_encryption_key':generate_symmetric_key(),'private_recall_enabled':True,
        'private_index_encryption_key':generate_symmetric_key()})
    engine=create_engine('sqlite+pysqlite:///:memory:');Base.metadata.create_all(engine)
    try:
        with Session(engine) as session:return run(session,settings)
    finally:engine.dispose()

if __name__=='__main__':
    import json
    print(json.dumps(isolated()))
