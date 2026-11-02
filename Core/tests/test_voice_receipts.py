import json,struct
from types import SimpleNamespace as NS
import httpx
import pytest
from openai import APITimeoutError
from sqlalchemy import select
from ahsan_os.crypto import generate_keypair
from ahsan_os.models import JobRun,ProjectionOutbox,Event
from ahsan_os.services import telegram
from ahsan_os.services.voice_status import update,followup,identity
from ahsan_os.services.telegram_intake import enqueue_update
from ahsan_os.services.telegram_delivery import reply_text
from ahsan_os.services.ai import AIInterpreter
from ahsan_os.services.conversation_history import store_private_turn
from ahsan_os.services.conversation import social_kind


def message(mid=701):
    return {'message_id':mid,'date':1792083600,'from':{'id':12345},'chat':{'id':12345,'type':'private'},
        'voice':{'file_id':'synthetic-not-real','duration':215}}


def test_voice_intake_ack_is_durable_idempotent_and_not_a_log(session,settings):
    raw=json.dumps({'update_id':700,'message':message()}).encode()
    enqueue_update(session,settings,raw);enqueue_update(session,settings,raw)
    jobs=list(session.scalars(select(ProjectionOutbox).order_by(ProjectionOutbox.created_at)))
    assert len(jobs)==2 and jobs[0].target=='telegram' and jobs[1].target=='telegram_inbound'
    assert 'Voice note received' in reply_text(jobs[0],settings)
    assert 'synthetic-not-real' not in json.dumps(jobs[0].payload)
    assert session.get(JobRun,identity(settings,701)).status=='queued'
    assert session.query(Event).count()==0


@pytest.mark.asyncio
async def test_transcription_timeout_gets_receipt_not_silent_retry_or_fake_recall(session,settings,monkeypatch):
    _,settings.worker_public_key=generate_keypair()
    async def download(*a):return b'synthetic-audio'
    def timeout(*a,**k):raise APITimeoutError(request=httpx.Request('POST','https://api.openai.com'))
    monkeypatch.setattr(telegram,'download_voice',download)
    monkeypatch.setattr(AIInterpreter,'transcribe_bytes',timeout)
    monkeypatch.setattr(telegram,'smart_coach_reply',lambda *a:pytest.fail('No reasoning about unheard voice'))
    result=await telegram.process_telegram_update(session,settings,json.dumps({'update_id':701,'message':message()}).encode())
    assert result['voice_unavailable']
    row=session.get(JobRun,identity(settings,701));assert row.status=='failed' and row.detail['failure_category']=='transcription_timeout'
    receipt=reply_text(session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.target=='telegram')),settings)
    assert 'timed out' in receipt and 'not read or logged' in receipt and 'not be retried automatically' in receipt
    assert session.query(Event).count()==0
    answer=followup(session,settings,{'reply_to_message':message()},'Did you check this?')
    assert 'timed out' in answer and 'web search' in answer and '🔒' not in answer


def test_voice_status_cannot_cross_owners_or_capture_unrelated_reply(session,settings):
    update(session,settings,message(),'synthetic','failed','transcription_timeout')
    other=settings.model_copy(update={'user_id':'other','telegram_allowed_user_id':888})
    assert followup(session,other,{'reply_to_message':message()},'Did you check this?') is None
    assert followup(session,settings,{'reply_to_message':message()},'What is the weather?') is None
    assert 'verified transcript' in followup(session,settings,{'reply_to_message':message(999)},'Did you check this?')


def test_three_minute_voice_is_in_limit_and_has_longer_provider_timeout(session,settings):
    seen=[]
    audio=b'OggS'+b'\0\0'+struct.pack('<Q',215*48000)+b'\0'*12+bytes([1,8])+b'OpusHead'
    interpreter=AIInterpreter(settings)
    def create(**kw):seen.append(kw);return NS(text='Synthetic transcript',usage=NS(input_tokens=100,output_tokens=5))
    interpreter.client=NS(audio=NS(transcriptions=NS(create=create)))
    assert interpreter.transcribe_bytes(audio,session=session)=='Synthetic transcript'
    assert seen[0]['timeout']==90.0 and seen[0]['file'].name=='voice.ogg'


@pytest.mark.parametrize('text',["Yes, I’m here.\n🔒","Okay, I’ll leave it as is.\n🔒",'🔒 Private-context recall\nYes, here.'])
def test_routine_privacy_decoration_removed(text):
    assert '🔒' not in telegram._clean_privacy_decoration(text)


@pytest.mark.asyncio
async def test_cached_transcript_not_downloaded_again_and_presence_has_no_badge(session,settings,monkeypatch):
    _,settings.worker_public_key=generate_keypair()
    store_private_turn(session,settings,f'{settings.user_id}:update:705','transcript','You there?');session.commit()
    async def forbidden(*a):pytest.fail('Cached transcript must not download again')
    monkeypatch.setattr(telegram,'download_voice',forbidden)
    monkeypatch.setattr(telegram,'smart_coach_reply',lambda *a:'Yes, I’m here.\n🔒')
    raw=json.dumps({'update_id':705,'message':message(705)}).encode()
    await telegram.process_telegram_update(session,settings,raw)
    receipt=reply_text(session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.target=='telegram')),settings)
    assert receipt=='Yes, I’m here.'
    assert session.get(JobRun,identity(settings,705)).status=='processed'
    assert (await telegram.process_telegram_update(session,settings,raw))['duplicate']
    assert social_kind('You there?')=='greeting'


@pytest.mark.asyncio
async def test_heard_voice_but_failed_interpretation_is_not_claimed_saved(session,settings,monkeypatch):
    _,settings.worker_public_key=generate_keypair()
    store_private_turn(session,settings,f'{settings.user_id}:update:706','transcript','A new family errand tomorrow');session.commit()
    def timeout(*a,**k):raise APITimeoutError(request=httpx.Request('POST','https://api.openai.com'))
    monkeypatch.setattr(AIInterpreter,'interpret',timeout)
    raw=json.dumps({'update_id':706,'message':message(706)}).encode()
    result=await telegram.process_telegram_update(session,settings,raw)
    assert result['voice_interpretation_unavailable']
    assert session.get(JobRun,identity(settings,706)).status=='transcribed_unprocessed'
    receipt=reply_text(session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.target=='telegram')),settings)
    assert 'was transcribed' in receipt and 'not claiming' in receipt and 'not be retried automatically' in receipt
    assert session.query(Event).count()==0
