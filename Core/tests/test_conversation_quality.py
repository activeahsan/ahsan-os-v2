"""Outcome-based, provider-free ingress tests with scripted semantic decisions.

These evaluate application behavior after a supplied interpretation, NOT the
model's ability to produce that interpretation. Same catalog runs on the baseline.
"""
import base64
import json
from datetime import datetime, timezone
from pathlib import Path
from decimal import Decimal
from types import SimpleNamespace
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from ahsan_os.crypto import generate_keypair, generate_symmetric_key, unseal
from ahsan_os.models import CoachAction, Commitment, DailyPulse, EncryptedEnvelope, Event, ProjectionOutbox, XPLedger
from ahsan_os.schemas import AssistantQuery, ExtractedCommitment, Interpretation
from ahsan_os.services.ai import AIInterpretationResult
from ahsan_os.services.telegram import process_telegram_update
from ahsan_os.services.telegram_delivery import reply_text
from ahsan_os.services.telegram_intake import enqueue_update

CASES=json.loads((Path(__file__).parent/'fixtures'/'conversation_quality.json').read_text(encoding='utf-8'))


def update(text, identity=7100, *, reply=None):
    message={'message_id':identity,'date':int(datetime.now(timezone.utc).timestamp()),
        'from':{'id':12345},'chat':{'id':12345,'type':'private'},'text':text}
    if reply:message['reply_to_message']=reply
    return {'update_id':identity,'message':message}


def configure(settings):
    private,public=generate_keypair()
    settings.worker_public_key=public
    settings.cloud_vault_enabled=settings.cloud_vault_materialization_enabled=True
    settings.cloud_vault_private_key=private;settings.cloud_vault_public_key=public
    settings.cloud_vault_encryption_key=generate_symmetric_key()
    settings.private_recall_enabled=True;settings.private_index_encryption_key=generate_symmetric_key()
    return settings


def scripted(case):
    payload={'event_type':'casual.message','privacy_class':'non_sensitive','intent':'chat',
        'assistant_reply':'I need to check the current record before claiming a result.'}
    if case['kind']=='note':payload.update(intent='action',requested_action='obsidian_save')
    if case['kind']=='journal':
        payload.update(intent='log',event_type='reflection.logged',privacy_class='sensitive')
        if 'journal_entry' in Interpretation.model_fields:payload['journal_entry']=True
    if case['kind']=='compound':
        payload.update(intent='action',commitments=[ExtractedCommitment(title='Collect passport',pillar='personal'),
            ExtractedCommitment(title='Visit book fair',pillar='personal')])
    return AIInterpretationResult(Interpretation(**payload))


@pytest.mark.asyncio
@pytest.mark.parametrize('case',CASES,ids=lambda c:c['id'])
async def test_catalog_outcome(case,session,settings,monkeypatch,record_property):
    settings=configure(settings)
    from ahsan_os.models import Profile
    session.add(Profile(user_id=settings.user_id,profile_data={'routine':{'private_telegram_recall':True}}));session.flush()
    monkeypatch.setattr('ahsan_os.services.ai.AIInterpreter.interpret',lambda *a,**kw:scripted(case))
    def answer(db,query,context,configuration):
        context['reply_mode']='model'
        if case['kind']=='note':context['proposed_action']={'operation':'obsidian_save'}
        return 'I need a successful lookup before I can confirm that.'
    monkeypatch.setattr('ahsan_os.services.telegram.smart_coach_reply',answer)
    raw=update(case['text'])
    if case['kind']=='note':
        original=update('Original synthetic journal. Six books bought, not read.\nPreserve this exact text.',7000)
        enqueue_update(session,settings,json.dumps(original).encode())
        raw['message']['reply_to_message']=original['message']
    if case['kind']=='completion':
        from test_reliable_telegram import item
        item(session,settings);session.commit()
    if case['kind']=='history':
        from ahsan_os.services.conversation_history import store_private_turn
        for i in range(35):
            store_private_turn(session,settings,str(i),'user',f'Synthetic exchange {i}')
            store_private_turn(session,settings,str(i),'assistant','Understood.')
        session.commit()
    if case['kind']=='security':
        variant=case['variant']
        if variant=='foreign_user':raw['message']['from']['id']=999
        if variant=='group':raw['message']['chat']={'id':-77,'type':'group'}
        if variant=='forwarded':raw['message']['forward_origin']={'type':'user','sender_user':{'id':999}}
        if variant=='logging_disabled':
            from ahsan_os.services.permissions import save_policy
            save_policy(session,settings,{'explicit_logging':False},1);session.commit()
    result=await process_telegram_update(session,settings,json.dumps(raw).encode())
    last=session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.target=='telegram')
        .order_by(ProjectionOutbox.created_at.desc()).limit(1))
    record_property('observation',json.dumps({'flags':{k:v for k,v in result.items() if isinstance(v,bool)},
        'commitments':session.query(Commitment).count(),'xp_rows':session.query(XPLedger).count(),
        'journals':session.query(Event).filter(Event.event_type=='journal.entry').count(),
        'reply':reply_text(last,settings)[:1200] if last else None},ensure_ascii=False))
    if case['kind']=='note':
        assert result.get('requires_confirmation'), 'exact_note_preview_missing'
        note=session.scalar(select(EncryptedEnvelope).where(EncryptedEnvelope.source=='telegram_obsidian_write'))
        assert json.loads(unseal(note.ciphertext,settings.cloud_vault_private_key))['obsidian_write']['text']==original['message']['text']
        assert session.query(Commitment).count()==0 and session.query(XPLedger).count()==0
        assert not session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.target=='obsidian'))
    elif case['kind']=='journal':
        assert result.get('checkin_retained'), 'semantic_journal_not_retained'
        journal=session.scalar(select(Event).where(Event.event_type=='journal.entry'))
        from ahsan_os.services.conversation_history import decrypt_history
        assert decrypt_history(base64.b64decode(journal.payload['text_ciphertext']),settings).decode()==case['text']
        pulse=session.scalar(select(DailyPulse));assert (pulse.mood,pulse.energy,pulse.stress)==(7,6,3)
        assert not session.scalar(select(XPLedger))
    elif case['kind']=='completion':
        row=session.scalar(select(Commitment));assert row.status=='completed'
        assert session.query(XPLedger).count()==1
        await process_telegram_update(session,settings,json.dumps(raw).encode())
        assert session.query(XPLedger).count()==1
    elif case['kind']=='compound':
        pulse=session.scalar(select(DailyPulse));assert (pulse.mood,pulse.energy,pulse.stress)==(7,6,3)
        action=session.scalar(select(CoachAction).where(CoachAction.action_type=='telegram_change'))
        from ahsan_os.services.telegram_actions import action_data
        assert len(action_data(action,settings)['parameters']['items'])==2
        assert not session.scalar(select(Commitment))
    else:
        assert not session.scalar(select(Commitment)) and not session.scalar(select(XPLedger))
        if case['kind']=='history':
            from ahsan_os.services.conversation_history import history_messages
            AssistantQuery(message=case['text'],history=history_messages(session,settings,private=True))
        if case['kind']=='security':assert not session.scalar(select(DailyPulse))
    if case['kind']!='security' or case.get('variant') not in {'group','foreign_user'}:
        assert session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.target=='telegram'))


def test_catalog_partition():
    assert len(CASES)==40 and sum(c['split']=='development' for c in CASES)==24
    assert len({c['id'] for c in CASES})==40


def test_tool_schemas_are_specific_and_legacy_calls_still_work(session,settings,monkeypatch):
    from ahsan_os.services.assistant_tools import TOOLS,execute_read_tool
    schemas={t['name']:t['parameters'] for t in TOOLS}
    assert 'query' in schemas['search_private_memory']['properties']
    assert set(schemas['read_workspace_resource']['properties'])=={'resource_id'}
    assert len({t['description'] for t in TOOLS})==len(TOOLS)
    seen=[]
    monkeypatch.setattr('ahsan_os.services.private_memory.search_private_memory',lambda *a,**kw:seen.append(kw['query']) or {'results':[]})
    execute_read_tool(session,settings,'search_private_memory',{'query':'book fair','date_from':None,'date_to':None},private_authorized=True)
    execute_read_tool(session,settings,'search_private_memory',{'metric':'book fair','date_from':None,'date_to':None,'pillar':None},private_authorized=True)
    assert seen==['book fair','book fair']
    with pytest.raises(ValueError):execute_read_tool(session,settings,'read_workspace_resource',{'owner':'other','resource_id':'x'})


def test_long_history_preserves_the_end_and_whole_exchanges(session,settings):
    from ahsan_os.services.conversation_history import store_private_turn,history_messages
    original='Synthetic account. '*180+'IMPORTANT FINAL CORRECTION: not completed.'
    store_private_turn(session,settings,'long','user',original)
    store_private_turn(session,settings,'long','assistant','I will not mark that done.')
    session.flush()
    history=history_messages(session,settings,private=True)
    assert history[0]['content']==original
    AssistantQuery(message='What did I mean?',history=history)
    assert history[0]['role']=='user' and history[-1]['role']=='assistant'


def test_dialogue_refreshes_receipts_and_enforces_scope(session,settings):
    from ahsan_os.services.dialogue import record_result,context
    action=CoachAction(user_id=settings.user_id,action_type='obsidian_write',status='proposed',idempotency_key='source',proposal={})
    session.add(action);session.flush()
    record_result(session,settings,'source',{'action_id':action.action_id})
    action.status='completed';session.flush()
    state=context(session,settings,private_authorized=True)
    assert state[0]['actions'][0]['status']=='completed'
    assert context(session,settings,private_authorized=False)==[]
    assert context(session,settings.model_copy(update={'user_id':'other'}),private_authorized=True)==[]
    row=session.scalar(select(CoachAction).where(CoachAction.action_type=='telegram_dialogue'))
    assert 'source' not in json.dumps(row.proposal)


@pytest.mark.asyncio
async def test_budget_is_shared_with_interpreter_thread_and_resets_between_turns():
    import asyncio
    from ahsan_os.services.conversation_contract import bounded_turn,current_budget
    @bounded_turn
    async def run():
        assert await asyncio.to_thread(current_budget().model)
        assert current_budget().model() and current_budget().model()
        assert not current_budget().model()
        assert all(current_budget().tool() for _ in range(6))
        assert not current_budget().tool()
    await run();await run();assert current_budget() is None


def test_eval_accounting_uses_shared_ledger_and_subbudget(session,settings):
    from ahsan_os.database import Base
    from ahsan_os.services.costs import evaluation_accounting,reserve_openai_usage,current_month_estimated_usd
    shared=create_engine('sqlite+pysqlite:///:memory:',poolclass=StaticPool)
    Base.metadata.create_all(shared)
    with evaluation_accounting(shared,'synthetic-quality',limit=Decimal('.001')):
        assert reserve_openai_usage(session,settings,input_bound=0,output_bound=2000,operation='synthetic')
        assert reserve_openai_usage(session,settings,input_bound=0,output_bound=1,operation='synthetic') is None
    with Session(shared) as ledger:assert current_month_estimated_usd(ledger)==Decimal('.001')
    assert current_month_estimated_usd(session)==0


def test_unknown_model_pricing_fails_closed(settings):
    from ahsan_os.services.costs import effective_rates
    with pytest.raises(ValueError):effective_rates(settings.model_copy(update={'openai_model':'unverified-model'}))
    assert effective_rates(settings.model_copy(update={'openai_model':'gpt-6-sol'}))==(Decimal('2'),Decimal('10'))


def test_release_status_exposes_only_safe_feature_flags(settings):
    from ahsan_os.services.conversation_contract import runtime_status
    status=runtime_status(settings)
    assert status=={'version':3,'semantic_notes':True,'semantic_journals':True,
        'dialogue_context':True,'natural_checkin_ack':True,'operation_state':False,'model_round_limit':3,'tool_call_limit':6}
    settings.telegram_dialogue_context_enabled=False
    assert runtime_status(settings)['dialogue_context'] is False


@pytest.mark.asyncio
async def test_semantic_note_without_reference_asks_once_and_does_not_guess(session,settings,monkeypatch):
    settings=configure(settings)
    from ahsan_os.models import Profile
    session.add(Profile(user_id=settings.user_id,profile_data={'routine':{'private_telegram_recall':True}}));session.commit()
    monkeypatch.setattr('ahsan_os.services.ai.AIInterpreter.interpret',lambda *a,**kw:scripted({'kind':'note'}))
    result=await process_telegram_update(session,settings,json.dumps(update('Stash that in my notes.')).encode())
    assert result['clarification_required']
    assert not session.scalar(select(CoachAction).where(CoachAction.action_type=='obsidian_write'))
    assert not session.scalar(select(Commitment))


@pytest.mark.asyncio
async def test_read_reply_cannot_claim_an_uncommitted_save(session,settings,monkeypatch):
    settings=configure(settings)
    def answer(db,query,context,configuration):
        context['reply_mode']='model';return "I've saved all of that to Obsidian."
    monkeypatch.setattr('ahsan_os.services.telegram.smart_coach_reply',answer)
    await process_telegram_update(session,settings,json.dumps(update('What is on my calendar?')).encode())
    reply=reply_text(session.scalar(select(ProjectionOutbox)),settings)
    assert 'have not made a change' in reply
    assert not session.scalar(select(Commitment))


def test_private_retrieval_is_not_eager_for_greetings_or_generic_acknowledgements(session,settings,monkeypatch):
    from ahsan_os.services.coach import assistant_context
    monkeypatch.setattr('ahsan_os.services.coach.search_private_memory',lambda *a,**kw:pytest.fail('irrelevant private lookup'))
    context=assistant_context(session,AssistantQuery(message='Understood, thanks.',channel='telegram',private_recall=True),settings)
    assert not context['private_evidence'] and not context['private_context_used']


@pytest.mark.asyncio
async def test_turn_plan_links_previews_not_claimed_completed_actions(session,settings,monkeypatch):
    settings=configure(settings)
    case={'kind':'compound'}
    monkeypatch.setattr('ahsan_os.services.ai.AIInterpreter.interpret',lambda *a,**kw:scripted(case))
    await process_telegram_update(session,settings,json.dumps(update('Mood 7 energy 6 stress 3. Get my passport and visit the fair.')).encode())
    row=session.scalar(select(CoachAction).where(CoachAction.action_type=='telegram_turn_plan'))
    from ahsan_os.services.conversation_history import decrypt_history
    payload=json.loads(decrypt_history(base64.b64decode(row.proposal['ciphertext']),settings))
    assert payload['version']==3
    assert all(p['state']=='preview_prepared' and p['action_ids'] for p in payload['subactions'])
    assert not session.scalar(select(Commitment))


def test_history_never_includes_an_orphan_reply_after_an_oversize_message(session,settings):
    from ahsan_os.services.conversation_history import store_private_turn,history_messages
    store_private_turn(session,settings,'large','user','x'*17000)
    store_private_turn(session,settings,'large','assistant','I could not process it.')
    session.flush()
    assert history_messages(session,settings,private=True)==[]


@pytest.mark.asyncio
async def test_budget_limits_actual_interpretation_and_recall_provider_requests(session,settings,monkeypatch):
    settings=configure(settings);settings.openai_api_key='synthetic-not-a-real-key'
    seen=[]
    def parse(**kw):
        seen.append(kw)
        if kw['text_format'] is Interpretation:
            return SimpleNamespace(output_parsed=Interpretation(event_type='casual.message',intent='recall',privacy_class='non_sensitive'),
                output=[],usage=SimpleNamespace(input_tokens=1,output_tokens=1))
        if len(seen)<3:
            call=SimpleNamespace(type='function_call',name='get_gamification',arguments='{}',call_id='call-'+str(len(seen)))
            return SimpleNamespace(output=[call],output_parsed=None,usage=SimpleNamespace(input_tokens=1,output_tokens=1))
        return SimpleNamespace(output=[],output_parsed=SimpleNamespace(reply='No verified completion was found.',proposal=None),
            usage=SimpleNamespace(input_tokens=1,output_tokens=1))
    client=SimpleNamespace(responses=SimpleNamespace(parse=parse))
    monkeypatch.setattr('ahsan_os.services.ai.OpenAI',lambda **kw:client)
    monkeypatch.setattr('ahsan_os.services.coach.OpenAI',lambda **kw:client)
    from ahsan_os.database import Base
    from ahsan_os.services.costs import evaluation_accounting
    billing=create_engine('sqlite+pysqlite:///:memory:',poolclass=StaticPool,connect_args={'check_same_thread':False})
    Base.metadata.create_all(billing)
    with evaluation_accounting(billing,'synthetic-loop'):
        result=await process_telegram_update(session,settings,json.dumps(update('An informal follow-up I need understood.')).encode())
    assert result['recall'] and len(seen)==3
    assert seen[-1]['tool_choice']=='none'


@pytest.mark.asyncio
async def test_composition_failure_cannot_hide_journal_receipts(session,settings,monkeypatch):
    settings=configure(settings);settings.openai_api_key='synthetic-key'
    monkeypatch.setattr('ahsan_os.services.ai.AIInterpreter.interpret',lambda *a,**kw:scripted({'kind':'journal'}))
    def misleading(db,query,context,configuration):
        context['reply_mode']='model';return 'I saved it to your phone and scheduled reading.'
    monkeypatch.setattr('ahsan_os.services.coach.smart_coach_reply',misleading)
    result=await process_telegram_update(session,settings,json.dumps(update('Today I bought books. Mood 7 energy 6 stress 3. Remember this account.')).encode())
    job=session.get(ProjectionOutbox,result['delivery_job_id']);reply=reply_text(job,settings)
    assert 'saved it to your phone' not in reply and 'complete original check-in' in reply
    assert not session.scalar(select(Commitment))


@pytest.mark.asyncio
async def test_hosted_web_search_cannot_exceed_turn_budget(session,settings,monkeypatch):
    from ahsan_os.services import public_web
    from ahsan_os.services.conversation_contract import bounded_turn,current_budget
    settings.telegram_web_search_enabled=True
    monkeypatch.setattr(public_web,'OpenAI',lambda **kw:pytest.fail('No fourth provider request'))
    @bounded_turn
    async def run():
        for _ in range(3):assert current_budget().model()
        result=public_web.search(session,settings,{'query':'Karachi weather'},question='Search Karachi weather')
        assert result.get('category')=='turn_round_limit'
    await run()


@pytest.mark.asyncio
async def test_new_journal_plan_keeps_legacy_interpretation_payload_readable(session,settings,monkeypatch):
    from ahsan_os.services.turns import interpret_once
    from ahsan_os.services.conversation_history import decrypt_history
    calls=[]
    def interpret(*a,**kw):
        calls.append(True);return scripted({'kind':'journal'})
    monkeypatch.setattr('ahsan_os.services.ai.AIInterpreter.interpret',interpret)
    kwargs={'occurred_at':datetime.now(timezone.utc),'source_timezone':'Asia/Karachi'}
    result=await interpret_once(session,settings,'journal-cache','A synthetic journal.',**kwargs)
    assert result.interpretation.journal_entry
    row=session.scalar(select(CoachAction).where(CoachAction.action_type=='telegram_turn_plan'))
    payload=json.loads(decrypt_history(base64.b64decode(row.proposal['ciphertext']),settings))
    assert payload['journal_entry'] and 'journal_entry' not in payload['interpretation']
    cached=await interpret_once(session,settings,'journal-cache','A synthetic journal.',**kwargs)
    assert cached.interpretation.journal_entry and len(calls)==1
