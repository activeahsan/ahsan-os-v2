import pytest
from sqlalchemy import select,func
from ahsan_os.crypto import generate_symmetric_key
from ahsan_os.vault_models import CloudVault,VaultDocument,VaultRevision
from ahsan_os.services.stream_backup import write_snapshot,restore_verify,frames,MAGIC
from test_postgres_repair import pg_engine

def populated(session,settings):
    from datetime import datetime,timezone
    v=CloudVault(user_id=settings.user_id,stored_bytes=1024);session.add(v);session.flush()
    d=VaultDocument(vault_id=v.vault_id,path_hmac='a'*64,revision=1);session.add(d);session.flush()
    session.add(VaultRevision(document_id=d.document_id,revision=1,ciphertext=b'private encrypted bytes',checksum='b'*64,byte_count=23,source='device'))
    session.commit()

def test_stream_exact_restore_and_legacy_dispatch(session,settings,tmp_path):
    from ahsan_os.services.cloud_backup import restore_isolated
    populated(session,settings);key=generate_symmetric_key();p=tmp_path/'encrypted'
    info=write_snapshot(session.get_bind(),p,key)
    assert b'private encrypted bytes' not in p.read_bytes()
    restored=restore_verify(p,key)
    assert restored['verified_rows']==info['rows']
    assert restore_isolated(p.read_bytes(),key)['verified_rows']==info['rows']
    assert session.scalar(select(func.count()).select_from(CloudVault))==1

def test_bounded_batch_preserves_exact_stream(session,settings,tmp_path):
    populated(session,settings);key=generate_symmetric_key();p=tmp_path/'batched'
    info=write_snapshot(session.get_bind(),p,key,batch_rows=32)
    assert restore_verify(p,key)['verified_rows']==info['rows']

@pytest.mark.parametrize('batch',[0,33,True,1.5])
def test_invalid_batch_rejected_before_output(session,tmp_path,batch):
    p=tmp_path/'invalid'
    with pytest.raises(ValueError):
        write_snapshot(session.get_bind(),p,generate_symmetric_key(),batch_rows=batch)
    assert not p.exists()

@pytest.mark.parametrize('damage',['truncate','tamper','trailing','wrong_key'])
def test_stream_rejects_damage(session,settings,tmp_path,damage):
    populated(session,settings);key=generate_symmetric_key();p=tmp_path/'encrypted';write_snapshot(session.get_bind(),p,key)
    raw=p.read_bytes()
    if damage=='truncate':p.write_bytes(raw[:-60])
    elif damage=='tamper':p.write_bytes(raw[:len(MAGIC)+10]+bytes([raw[len(MAGIC)+10]^1])+raw[len(MAGIC)+11:])
    elif damage=='trailing':p.write_bytes(raw+b'extra')
    else:key=generate_symmetric_key()
    with pytest.raises(Exception):restore_verify(p,key)

def test_stream_rejects_swapped_authenticated_frames(session,settings,tmp_path):
    import struct
    populated(session,settings);key=generate_symmetric_key();p=tmp_path/'encrypted';write_snapshot(session.get_bind(),p,key)
    raw=p.read_bytes();offset=len(MAGIC);parts=[]
    while offset<len(raw):
        n=struct.unpack('>I',raw[offset:offset+4])[0];parts.append(raw[offset:offset+4+n]);offset+=4+n
    parts[0],parts[1]=parts[1],parts[0];p.write_bytes(MAGIC+b''.join(parts))
    with pytest.raises(ValueError):list(frames(p,key))

def test_postgres_stream_restore_rolls_back_schema(pg_engine,settings,tmp_path):
    from sqlalchemy.orm import Session
    from sqlalchemy import text
    from ahsan_os.models import Event
    from datetime import datetime,timezone,date
    with Session(pg_engine) as s:
        populated(s,settings)
        parent=Event(event_id='z'*36,user_id=settings.user_id,source='synthetic',source_event_id='parent',event_type='synthetic',occurred_at_utc=datetime.now(timezone.utc),source_timezone='UTC',operational_timezone='UTC',operational_date=date.today(),privacy_class='non_sensitive',payload={})
        s.add(parent);s.commit()
        child=Event(event_id='a'*36,user_id=settings.user_id,source='synthetic',source_event_id='child',event_type='synthetic',occurred_at_utc=datetime.now(timezone.utc),source_timezone='UTC',operational_timezone='UTC',operational_date=date.today(),privacy_class='non_sensitive',payload={},supersedes_event_id=parent.event_id)
        s.add(child);s.commit()
    key=generate_symmetric_key();p=tmp_path/'pg-encrypted';info=write_snapshot(pg_engine,p,key)
    verified=restore_verify(p,key,pg_engine)
    assert verified['verified_rows']==info['rows']
    with pg_engine.connect() as c:
        assert c.scalar(text("select count(*) from information_schema.schemata where schema_name like 'ahsan_restore_%'"))==0
