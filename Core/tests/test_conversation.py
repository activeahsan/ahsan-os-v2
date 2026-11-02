"""Conversational continuity with synthetic identities, no external model calls."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import pytest
from sqlalchemy import select
from ahsan_os.models import CoachAction, Commitment, Conversation, Event, Profile, ProjectionOutbox, XPLedger
from ahsan_os.crypto import generate_keypair
from ahsan_os.schemas import AssistantQuery, EventCreate
from ahsan_os.services.conversation import continuity_context,social_context,social_fallback,social_kind
from ahsan_os.services.conversation_history import store_private_turn
from ahsan_os.services.event_store import create_event
from ahsan_os.services.telegram_delivery import reply_text
from ahsan_os.services import coach,telegram

NOW=datetime(2026,10,15,12,tzinfo=timezone.utc)


def turn(session,settings,text,*,hours=24,source='previous',role='user'):
    store_private_turn(session,settings,source,role,text,occurred_at=NOW-timedelta(hours=hours))
    session.flush()


def test_next_day_callback_uses_original_user_statement_and_dates(session,settings):
    turn(session,settings,"I'm working on the algebra exercises")
    c=continuity_context(session,settings,private_authorized=True,now=NOW,proactive=True)
    assert c['focus_candidates'][0]['topic']=='the algebra exercises'
    assert c['focus_candidates'][0]['local_date']=='2026-10-14'
    assert c['local_date']=='2026-10-15'
    assert c['focus_candidates'][0]['basis']=='user_statement_not_verified_activity'


def test_assistant_suggestion_is_not_a_user_goal_and_stale_plan_is_not_a_callback(session,settings):
    turn(session,settings,"I'm working on the chemistry revision",role='assistant',hours=2)
    turn(session,settings,"I'll study the physics chapter",hours=72)
    c=continuity_context(session,settings,private_authorized=True,now=NOW,proactive=True)
    assert c['focus_candidates']==[]


def test_later_completion_suppresses_the_earlier_focus(session,settings):
    turn(session,settings,"I'm working on the algebra exercises",hours=24)
    turn(session,settings,'I completed the algebra exercises',hours=2,source='done')
    assert continuity_context(session,settings,private_authorized=True,now=NOW)['focus_candidates']==[]


def test_completed_commitment_suppresses_callback(session,settings):
    turn(session,settings,"I'm working on the algebra exercises")
    event,_=create_event(session,EventCreate(source='synthetic',source_event_id='commitment',event_type='plan.commitment',
        occurred_at_utc=NOW,source_timezone='Asia/Karachi',operational_timezone='Asia/Karachi',
        privacy_class='non_sensitive',payload={},confidence=1),settings)
    session.add(Commitment(event_id=event.event_id,title='Algebra exercises',pillar='learning',status='completed',updated_at=NOW))
    session.flush()
    assert continuity_context(session,settings,private_authorized=True,now=NOW)['focus_candidates']==[]


def test_no_private_consent_or_foreign_owner_context(session,settings,monkeypatch):
    turn(session,settings,"I'll study the algebra exercises")
    other=settings.model_copy(update={'user_id':'unrelated-owner'})
    turn(session,other,"I'm working on unrelated project")
    c=continuity_context(session,settings,private_authorized=True,now=NOW)
    assert 'unrelated' not in json.dumps(c)
    monkeypatch.setattr('ahsan_os.services.conversation.decrypt_secret',lambda *a:pytest.fail('Must not decrypt without consent'))
    c=continuity_context(session,settings,private_authorized=False,now=NOW)
    assert c['recent_user_turns']==[] and c['focus_candidates']==[]


def test_greetings_do_not_seed_private_health_or_local_only_prose(session,settings):
    turn(session,settings,'My medical diagnosis is confidential',hours=3)
    turn(session,settings,'I am working on intimate details',hours=2)
    turn(session,settings,'My stress is 8 and energy is 3',hours=1)
    c=social_context(session,settings,'greeting',private_authorized=True,now=NOW)
    assert c['continuity']['recent_user_turns']==[] and c['continuity']['focus_candidates']==[]


def test_repeat_greeting_and_rest_day_fallback_do_not_push_agenda(session,settings):
    turn(session,settings,'hello',hours=.01)
    c=social_context(session,settings,'greeting',private_authorized=True,now=NOW)
    assert c['continuity']['recently_greeted']
    reply=social_fallback(c,'provider_unavailable')
    assert 'feature' not in reply and 'basic response' in reply
    session.add(Profile(user_id=settings.user_id,profile_data={'rest_day_operational_date':'2026-10-15'}));session.flush()
    c=social_context(session,settings,'greeting',private_authorized=True,now=NOW)
    assert 'No work agenda' in social_fallback(c,'provider_unavailable')


def model_stub(monkeypatch,replies):
    calls=[]
    def parse(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(output=[],output_parsed=SimpleNamespace(reply=replies[len(calls)-1],proposal=None),usage=None)
    monkeypatch.setattr(coach,'OpenAI',lambda **kwargs:SimpleNamespace(responses=SimpleNamespace(parse=parse)))
    monkeypatch.setattr(coach,'reserve_openai_usage',lambda *a,**k:'synthetic-reservation')
    return calls


def test_greeting_uses_reasoning_model_once_with_bounded_context_and_no_search(session,settings,monkeypatch):
    settings.openai_api_key='synthetic-key-not-a-real-key'
    turn(session,settings,"I'm working on the algebra exercises")
    c=social_context(session,settings,'greeting',private_authorized=True,now=NOW)
    calls=model_stub(monkeypatch,['Hey Ahsan—want to pick up those algebra exercises, or something else today?'])
    reply=coach.smart_coach_reply(session,AssistantQuery(message='hello',channel='telegram',private_recall=True),c,settings)
    assert 'algebra' in reply and c['reply_mode']=='model' and len(calls)==1
    assert calls[0]['model']==settings.openai_model and calls[0]['reasoning']=={'effort':'medium'}
    assert calls[0]['tool_choice']=='none' and calls[0]['store'] is False
    assert calls[0]['tools']==[]
    assert 'algebra exercises' in json.dumps(calls[0]['input'])
    assert not session.scalar(select(Event)) and not session.scalar(select(CoachAction))


def test_model_can_answer_repeat_greeting_in_context_not_replay_canned_features(session,settings,monkeypatch):
    settings.openai_api_key='synthetic-key-not-a-real-key'
    turn(session,settings,"I'm working on the algebra exercises")
    calls=model_stub(monkeypatch,['Hey Ahsan. Want to continue the algebra exercises?','Hey—what’s on your mind?'])
    query=AssistantQuery(message='hello',channel='telegram',private_recall=True)
    first=coach.smart_coach_reply(session,query,social_context(session,settings,'greeting',private_authorized=True,now=NOW),settings)
    query.history=[{'role':'assistant','content':first},{'role':'user','content':'hello again'}]
    second=coach.smart_coach_reply(session,query,social_context(session,settings,'greeting',private_authorized=True,now=NOW),settings)
    assert first!=second and calls[1]['input'][1]['content']==first


def test_hard_budget_blocks_greeting_model_and_explains_basic_fallback(session,settings,monkeypatch):
    settings.openai_api_key='synthetic-key-not-a-real-key'
    monkeypatch.setattr(coach,'analysis_allowed',lambda *a,**k:False)
    monkeypatch.setattr(coach,'OpenAI',lambda **k:pytest.fail('No model request above ceiling'))
    c=social_context(session,settings,'greeting',now=NOW)
    reply=coach.smart_coach_reply(session,AssistantQuery(message='hi'),c,settings)
    assert c['reply_mode']=='basic' and c['fallback_category']=='budget_unavailable' and 'basic response' in reply


def test_archived_work_routine_does_not_resurface_an_employed_shift(session,settings):
    turn(session,settings,"I'll work on the manager shift checklist")
    c=continuity_context(session,settings,private_authorized=True,now=NOW,proactive=True)
    assert c['job_work_active'] is False and c['focus_candidates']==[]


@pytest.mark.asyncio
async def test_telegram_greeting_is_encrypted_read_only_and_has_mode_receipt(session,settings,monkeypatch):
    _,settings.worker_public_key=generate_keypair()
    session.add(Profile(user_id=settings.user_id,profile_data={'routine':{'private_telegram_recall':True}}));session.flush()
    def answer(db,query,context,configuration):
        assert context['conversation_kind']=='greeting'
        context['reply_mode']='model'
        return 'Hey Ahsan—what are you thinking about?'
    monkeypatch.setattr(telegram,'smart_coach_reply',answer)
    raw=json.dumps({'update_id':8001,'message':{'from':{'id':12345},'chat':{'id':12345,'type':'private'},
        'date':int(NOW.timestamp()),'text':'hello'}}).encode()
    result=await telegram.process_telegram_update(session,settings,raw)
    job=session.scalar(select(ProjectionOutbox))
    assert result['greeting'] and result['reply_mode']=='model'
    assert 'what are you thinking' in reply_text(job,settings)
    assert job.payload['reply_mode']=='model' and 'text' not in job.payload
    assert not session.scalar(select(Event)) and not session.scalar(select(XPLedger)) and not session.scalar(select(CoachAction))


@pytest.mark.parametrize('text',['hello?','hey again','good morning','where were we?','Where are we?',
    'where are we at?','where did we leave off?','catch me up','what were we doing?',"what's up?",'thanks','I’m back'])
def test_common_conversational_turns_are_not_logged_as_activities(text):
    assert social_kind(text)


@pytest.mark.asyncio
async def test_where_are_we_uses_conversation_not_general_recall(session,settings,monkeypatch):
    _,settings.worker_public_key=generate_keypair()
    session.add(Profile(user_id=settings.user_id,profile_data={'routine':{'private_telegram_recall':True}}));session.flush()
    def answer(db,query,context,configuration):
        assert context['conversation_kind']=='followup'
        assert context['data']=={} and context['private_evidence']==[]
        context['reply_mode']='model'
        return 'We were making the assistant easier to talk to. Want to continue that?'
    monkeypatch.setattr(telegram,'smart_coach_reply',answer)
    monkeypatch.setattr(telegram,'assistant_context',lambda *a,**k:pytest.fail('No automatic record snapshot for casual continuity'))
    raw=json.dumps({'update_id':8002,'message':{'from':{'id':12345},'chat':{'id':12345,'type':'private'},
        'date':int(NOW.timestamp()),'text':'Where are we?'}}).encode()
    result=await telegram.process_telegram_update(session,settings,raw)
    job=session.scalar(select(ProjectionOutbox))
    assert result['conversational'] and result['reply_mode']=='model'
    assert job.payload['conversation_kind']=='followup'
    assert not session.scalar(select(Event)) and not session.scalar(select(XPLedger))
