"""Synthetic Discord fixtures only. Providers are denied by conftest."""
import asyncio
from datetime import timedelta
import json
import pytest
from sqlalchemy import select,func
from ahsan_os.models import utc_now,ProjectionOutbox,EncryptedEnvelope,Event,Conversation
from ahsan_os.services import discord_intake as intake,discord_channel as delivery
from ahsan_os.services.message_channel import using_channel,message_identity
from test_postgres_repair import pg_engine


@pytest.fixture
def discord_cfg(settings,monkeypatch):
    settings.notification_channel='discord';settings.discord_owner_id='123456789012345678'
    settings.discord_dm_channel_id='234567890123456789';settings.discord_bot_token='synthetic-discord-token'
    settings.worker_jobs_not_before=utc_now()-timedelta(hours=1)
    monkeypatch.setattr('ahsan_os.settings.get_settings',lambda:settings)
    async def verified(s):return True
    monkeypatch.setattr(delivery,'verify_destination',verified)
    return settings


def message(s,**changes):
    return {'id':'345678901234567890','channel_id':s.discord_dm_channel_id,
            'author':{'id':s.discord_owner_id},'content':'Synthetic owner message',
            'timestamp':utc_now().isoformat(),'attachments':[],**changes}


@pytest.mark.parametrize('changes',[{'guild_id':'123'},{'author':{'id':'999'}},
    {'author':{'id':'123456789012345678','bot':True}},{'channel_id':'other'}])
def test_intake_rejects_non_owner_and_non_private(discord_cfg,changes):
    with pytest.raises(ValueError):intake.normalize(discord_cfg,message(discord_cfg,**changes))


def test_intake_encrypted_idempotent_and_prospective(session,discord_cfg):
    item=message(discord_cfg)
    a=intake.enqueue(session,discord_cfg,item);b=intake.enqueue(session,discord_cfg,item)
    assert a['request_id']==b['request_id'] and b['duplicate']
    assert session.scalar(select(func.count()).select_from(ProjectionOutbox))==1
    row=session.scalar(select(EncryptedEnvelope))
    assert row.source=='discord_inbound' and b'Synthetic owner message' not in row.ciphertext
    assert 'Synthetic owner message' not in str(session.scalar(select(ProjectionOutbox)).payload)
    assert intake.normalize(discord_cfg,message(discord_cfg,timestamp=(utc_now()-timedelta(days=1)).isoformat())) is None


def test_discord_sources_do_not_masquerade_as_telegram(session,discord_cfg):
    from ahsan_os.services.event_store import create_event,find_event
    from ahsan_os.schemas import EventCreate
    from ahsan_os.services.conversation_history import store_private_turn
    with using_channel('discord'):
        identity=message_identity(discord_cfg,123)
        event,_=create_event(session,EventCreate(source='telegram',source_event_id=identity,event_type='synthetic',
            occurred_at_utc=utc_now(),source_timezone='Asia/Karachi',operational_timezone='Asia/Karachi',
            privacy_class='non_sensitive',payload={}),discord_cfg)
        store_private_turn(session,discord_cfg,identity,'user','Synthetic private context')
        session.flush()
        assert event.source=='discord' and ':discord:' in identity
        assert find_event(session,'telegram',identity,discord_cfg.user_id).event_id==event.event_id
        assert session.scalar(select(Conversation)).source=='discord'
    assert ':discord:' not in message_identity(discord_cfg,123)


def test_chunks_preserve_every_character_and_unicode():
    original=('😀 paragraph\n\n'*500)+'end'
    parts=list(delivery.chunks(original))
    assert ''.join(parts)==original
    assert all(len(p.encode('utf-16-le'))//2<=1900 for p in parts)


def test_buttons_preserve_exact_controls_and_use_no_admin_scope():
    result=delivery.components({'inline_keyboard':[[{'text':'Snooze','callback_data':'an:s:'+'a'*32}],
        [{'text':'Open ChatGPT','url':'https://chatgpt.com/'}]]})
    assert result[0]['components'][0]['custom_id']=='an:s:'+'a'*32
    assert result[1]['components'][0]['style']==5


def test_delivery_blocks_mentions_and_uses_only_pinned_dm(discord_cfg,monkeypatch):
    calls=[]
    async def fake(s,method,path,payload):
        calls.append((method,path,payload));return {'id':str(456789012345678900+len(calls))}
    monkeypatch.setattr(delivery,'api',fake)
    receipts=asyncio.run(delivery.send_message(discord_cfg,discord_cfg.telegram_allowed_user_id,'@everyone '+'x'*2100))
    assert len(receipts)==2
    assert all(p['allowed_mentions']=={'parse':[]} and path=='/channels/'+discord_cfg.discord_dm_channel_id+'/messages' for _,path,p in calls)
    with pytest.raises(ValueError):asyncio.run(delivery.send_message(discord_cfg,999,'Private'))


def test_routine_delivery_is_one_physical_message_without_truncation(discord_cfg,monkeypatch):
    calls=[]
    async def fake(s,method,path,payload):
        calls.append(payload);return {'id':'456789012345678901'}
    monkeypatch.setattr(delivery,'api',fake)
    original='😀'*1500
    receipts=asyncio.run(delivery.send_message(discord_cfg,discord_cfg.telegram_allowed_user_id,original,routine=True))
    assert len(receipts)==len(calls)==1
    assert calls[0]['embeds'][0]['description']==original
    with pytest.raises(ValueError):
        asyncio.run(delivery.send_message(discord_cfg,discord_cfg.telegram_allowed_user_id,'x'*4097,routine=True))
    assert len(calls)==1


def test_uncertain_partial_delivery_preserves_receipts(discord_cfg,monkeypatch):
    import httpx
    from ahsan_os.services.telegram import TelegramDeliveryUnknown
    calls=[]
    async def fake(*args):
        calls.append(1)
        if len(calls)>1:raise httpx.ReadTimeout('synthetic')
        return {'id':'456789012345678901'}
    monkeypatch.setattr(delivery,'api',fake)
    with pytest.raises(TelegramDeliveryUnknown) as error:
        asyncio.run(delivery.send_message(discord_cfg,discord_cfg.telegram_allowed_user_id,'x'*2100))
    assert error.value.receipts==[456789012345678901]


@pytest.mark.parametrize('text',['@everyone <@999> <@&888> reminder', 'x'*1900, 'x'*4096])
def test_routine_guild_mentions_only_verified_owner_once(discord_cfg,monkeypatch,text):
    discord_cfg.discord_guild_id='987654321012345678'
    calls=[]
    async def fake(s,method,path,payload):
        calls.append(payload);return {'id':'456789012345678901'}
    monkeypatch.setattr(delivery,'api',fake)
    receipts=asyncio.run(delivery.send_message(discord_cfg,discord_cfg.telegram_allowed_user_id,text,routine=True))
    assert len(calls)==len(receipts)==1
    payload=calls[0]
    assert payload['allowed_mentions']=={'parse':[], 'users':[discord_cfg.discord_owner_id], 'replied_user':False}
    assert payload['content'].startswith('<@'+discord_cfg.discord_owner_id+'>')
    assert not payload['flags']&4096
    assert len(payload['content'].encode('utf-16-le'))//2<=2000
    if payload.get('embeds'):assert payload['embeds'][0]['description']==text


def test_voice_reference_cannot_download_other_channel(discord_cfg):
    with pytest.raises(ValueError):asyncio.run(delivery.download_voice(discord_cfg,'discord:999:111:222'))


def test_exact_help_job_and_reply_use_discord_without_personal_writes(session,discord_cfg,monkeypatch):
    from sqlalchemy.orm import Session
    from ahsan_os import worker
    from ahsan_os.models import XPLedger
    from ahsan_os.services.telegram_delivery import reply_text
    s=discord_cfg;s.worker_execution_mode='normal'
    monkeypatch.setattr(worker,'get_settings',lambda:s)
    monkeypatch.setattr(worker,'SessionLocal',lambda:Session(session.bind,expire_on_commit=False))
    calls=[]
    async def fake(cfg,method,path,payload):
        calls.append((method,path,payload));return {'id':'456789012345678901'}
    monkeypatch.setattr(delivery,'api',fake)
    intake.enqueue(session,s,message(s,content='/help'))
    job=session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.target=='discord_inbound'))
    assert worker.process_one_job(only_job_id=job.job_id)
    session.expire_all();assert job.status=='completed'
    reply=session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.job_type=='encrypted_reply'))
    assert reply and reply.payload['notification_channel']=='discord'
    assert 'help' in reply_text(reply,s)
    assert worker.process_one_job(only_job_id=reply.job_id)
    session.expire_all();assert reply.status=='completed' and reply.payload['delivery_channel']=='discord'
    assert len(calls)==1 and calls[0][1].endswith('/messages')
    assert not worker.process_one_job(only_job_id=reply.job_id)
    assert session.scalar(select(func.count()).select_from(Event))==0
    assert session.scalar(select(func.count()).select_from(XPLedger))==0


def test_reused_canonical_handler_sees_discord_context(session,discord_cfg,monkeypatch):
    from ahsan_os.services import telegram
    from ahsan_os.services.message_channel import channel
    intake.enqueue(session,discord_cfg,message(discord_cfg))
    job=session.scalar(select(ProjectionOutbox));seen=[]
    async def fake(db,s,raw):
        seen.append((channel(),json.loads(raw)['transport']));return {'ok':True}
    monkeypatch.setattr(telegram,'process_telegram_update',fake)
    asyncio.run(intake.process_incoming(session,discord_cfg,job))
    assert seen==[('discord','discord')] and channel()=='telegram'


def test_postgres_discord_snowflake_claim(pg_engine,discord_cfg,monkeypatch):
    from sqlalchemy.orm import Session
    from ahsan_os import worker
    s=discord_cfg;s.worker_execution_mode='normal'
    monkeypatch.setattr(worker,'get_settings',lambda:s)
    monkeypatch.setattr(worker,'SessionLocal',lambda:Session(pg_engine,expire_on_commit=False))
    async def fake(db,cfg,job):return {'ok':True}
    monkeypatch.setattr(intake,'process_incoming',fake)
    with Session(pg_engine) as db:
        intake.enqueue(db,s,message(s,content='/help'))
        identity=db.scalar(select(ProjectionOutbox.job_id))
    assert worker.process_one_job(only_job_id=identity)
    with Session(pg_engine) as db:assert db.get(ProjectionOutbox,identity).status=='completed'


def test_reply_metadata_is_resolved_from_exact_owner_message(session,discord_cfg,monkeypatch):
    from ahsan_os.services import telegram
    captured=[];paths=[]
    async def fake_api(s,method,path):
        paths.append(path)
        return {'author':{'id':s.discord_owner_id},'attachments':[{'content_type':'audio/ogg'}]}
    async def handle(db,s,raw):
        captured.append(json.loads(raw));return {'ok':True}
    monkeypatch.setattr(delivery,'api',fake_api)
    monkeypatch.setattr(telegram,'process_telegram_update',handle)
    intake.enqueue(session,discord_cfg,message(discord_cfg,message_reference={'message_id':'456789012345678901'}))
    asyncio.run(intake.process_incoming(session,discord_cfg,session.scalar(select(ProjectionOutbox))))
    quoted=captured[0]['message']['reply_to_message']
    assert quoted['from']['id']==discord_cfg.telegram_allowed_user_id and quoted['voice']
    assert paths==['/channels/'+discord_cfg.discord_dm_channel_id+'/messages/456789012345678901']


def test_reply_and_voice_references_are_channel_namespaced(discord_cfg):
    from ahsan_os.services.telegram_references import reference_id
    from ahsan_os.services.voice_status import identity
    legacy=(reference_id(discord_cfg,123),identity(discord_cfg,123))
    with using_channel('discord'):
        assert reference_id(discord_cfg,123)!=legacy[0]
        assert identity(discord_cfg,123)!=legacy[1]


def private_destination(s):
    return {'id':s.discord_dm_channel_id,'guild_id':s.discord_guild_id,'type':0,
            'permission_overwrites':[{'id':s.discord_guild_id,'type':0,'deny':'1024','allow':'0'},
                {'id':s.discord_application_id,'type':1,'allow':'3072','deny':'0'}]}


def test_private_server_requires_exact_owner_channel_and_private_overwrites(discord_cfg):
    s=discord_cfg;s.discord_guild_id='567890123456789012';s.discord_application_id='678901234567890123'
    item=message(s,guild_id=s.discord_guild_id)
    assert intake.normalize(s,item)['discord_provenance']['guild_id']==s.discord_guild_id
    with pytest.raises(ValueError):intake.normalize(s,message(s))
    channel=private_destination(s);guild={'id':s.discord_guild_id,'owner_id':s.discord_owner_id}
    delivery.validate_destination(s,channel,guild,[])
    channel['permission_overwrites'].append({'id':'999','type':1,'allow':'1024','deny':'0'})
    with pytest.raises(ValueError):delivery.validate_destination(s,channel,guild,[])


@pytest.mark.parametrize('case',['public','wrong_owner','admin_role','bot_cannot_send'])
def test_unsafe_destination_never_qualifies_for_delivery(discord_cfg,case):
    s=discord_cfg;s.discord_guild_id='567890123456789012';s.discord_application_id='678901234567890123'
    channel=private_destination(s);guild={'id':s.discord_guild_id,'owner_id':s.discord_owner_id};roles=[]
    if case=='public':channel['permission_overwrites'][0]['deny']='0'
    if case=='wrong_owner':guild['owner_id']='999'
    if case=='admin_role':roles=[{'id':'888','permissions':'8'}]
    if case=='bot_cannot_send':channel['permission_overwrites'][1]['allow']='1024'
    with pytest.raises(ValueError):delivery.validate_destination(s,channel,guild,roles)


def test_standard_private_channel_inherits_send_without_becoming_public(discord_cfg):
    s=discord_cfg;s.discord_guild_id='567890123456789012';s.discord_application_id='678901234567890123'
    channel=private_destination(s);channel['permission_overwrites'][1]['allow']='1024'
    guild={'id':s.discord_guild_id,'owner_id':s.discord_owner_id}
    roles=[{'id':s.discord_guild_id,'permissions':'2048'}]
    delivery.validate_destination(s,channel,guild,roles)
    channel['permission_overwrites'][1]['deny']='2048'
    with pytest.raises(ValueError):delivery.validate_destination(s,channel,guild,roles)
