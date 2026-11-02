from decimal import Decimal
from types import SimpleNamespace as NS
import json
import pytest
from sqlalchemy import select
from ahsan_os.models import JobRun
from ahsan_os.services import public_web as web, coach
from ahsan_os.services.costs import reserve_openai_usage, record_openai_usage, current_month_estimated_usd
from ahsan_os.services.permissions import save_policy
from ahsan_os.schemas import AssistantQuery


def test_public_terms_must_come_from_current_message():
    assert web.public_query({'query':'Karachi weather forecast'},'Check Karachi weather today')=='Check Karachi weather today'
    assert web.public_query({'query':'hidden note phrase'},'What is the weather?')=='What is the weather?'
    for args,question in [({'query':'my passport 123456'},'my passport 123456'),
        ({'query':'secret token'},'secret token'),({'query':'https://example.com?token=x'},'https://example.com?token=x'),
        ({'query':'private records'},'private records'),({'query':'public','extra':'bad'},'public')]:
        with pytest.raises(ValueError):web.public_query(args,question)


@pytest.mark.parametrize('url',['http://example.com','https://127.0.0.1/a','https://10.0.0.1/a',
    'https://localhost/a','https://foo.internal/a','javascript:alert(1)','https://user:pass@example.com/a'])
def test_non_public_citations_rejected(url):
    assert web.public_url(url) is None


def provider(monkeypatch, *, fail=False, cited=True):
    seen=[]
    def create(**kw):
        seen.append(kw)
        if fail:raise RuntimeError('synthetic provider error with private payload')
        return NS(output=[NS(type='web_search_call',status='completed'),
            NS(type='message',content=[NS(annotations=[NS(type='url_citation',url='https://example.com/weather?tracking=x',title='Weather')] if cited else [])])],
            output_text='Public evidence only',usage=NS(input_tokens=100,output_tokens=20))
    monkeypatch.setattr(web,'OpenAI',lambda **kw:NS(responses=NS(create=create)))
    return seen


def test_isolated_search_has_no_private_context_and_accounts_fee(session,settings,monkeypatch):
    settings.telegram_web_search_enabled=True
    seen=provider(monkeypatch)
    result=web.search(session,settings,{'query':'Karachi weather'},question='Search Karachi weather')
    assert result['scope']=='public_web' and result['sources'][0]['url']=='https://example.com/weather'
    assert seen[0]['input']=='Search Karachi weather' and 'history' not in seen[0]
    assert seen[0]['max_tool_calls']==1 and seen[0]['store'] is False
    assert seen[0]['include']==['web_search_call.action.sources']
    assert seen[0]['tools'][0]['filters']['allowed_domains']==['pmd.gov.pk','weather.com','accuweather.com']
    assert seen[0]['model']==settings.openai_model and seen[0]['reasoning']=={'effort':'medium'}
    rows=list(session.scalars(select(JobRun)))
    assert len(rows)==1 and rows[0].status=='completed'
    assert Decimal(rows[0].detail['estimated_usd'])>=Decimal('.01')
    assert 'Karachi' not in json.dumps(rows[0].detail)


def test_search_budget_and_permission_fail_closed(session,settings,monkeypatch):
    settings.telegram_web_search_enabled=True
    settings.openai_monthly_hard_ceiling_usd=.005
    provider(monkeypatch)
    assert 'budget' in web.search(session,settings,{'query':'weather'},question='weather')['error']
    save_policy(session,settings,{'web_search':False},1);session.commit()
    with pytest.raises(ValueError):web.search(session,settings,{'query':'weather'},question='weather')


def test_timeout_keeps_conservative_reservation(session,settings,monkeypatch):
    settings.telegram_web_search_enabled=True
    provider(monkeypatch,fail=True)
    assert 'unavailable' in web.search(session,settings,{'query':'weather'},question='weather')['error']
    row=session.scalar(select(JobRun));assert row.status=='reserved'
    assert Decimal(row.detail['estimated_usd'])>Decimal('.01')


def test_uncited_search_cannot_claim_verification(session,settings,monkeypatch):
    settings.telegram_web_search_enabled=True
    provider(monkeypatch,cited=False)
    assert web.search(session,settings,{'query':'weather'},question='weather')['category']=='uncited_or_incomplete_result'


def test_tool_fee_cannot_bypass_ceiling(session,settings):
    settings.openai_monthly_hard_ceiling_usd=.009
    assert reserve_openai_usage(session,settings,input_bound=1,output_bound=1,operation='test',tool_cost_usd=web.SEARCH_FEE) is None
    settings.openai_monthly_hard_ceiling_usd=5
    rid=reserve_openai_usage(session,settings,input_bound=10,output_bound=10,operation='test',tool_cost_usd=web.SEARCH_FEE)
    record_openai_usage(session,settings,input_tokens=1,output_tokens=1,operation='test',reservation_id=rid,tool_cost_usd=web.SEARCH_FEE)
    assert current_month_estimated_usd(session)>=Decimal('.01')


def test_coach_search_is_telegram_only_bounded_and_cannot_propose_writes(session,settings,monkeypatch):
    settings.openai_api_key='synthetic';settings.telegram_web_search_enabled=True
    parsed_calls=[]
    def parse(**kw):
        parsed_calls.append(kw)
        if len(parsed_calls)==1:
            return NS(output=[NS(type='function_call',name='search_public_web',arguments='{"query":"weather"}',call_id='a'),
                NS(type='function_call',name='search_public_web',arguments='{"query":"weather"}',call_id='b')],usage=None)
        return NS(output=[],output_parsed=NS(reply='Sunny, according to the source.',proposal=NS(model_dump=lambda:{'operation':'bad'})),usage=None)
    monkeypatch.setattr(coach,'OpenAI',lambda **kw:NS(responses=NS(parse=parse)))
    monkeypatch.setattr(coach,'reserve_openai_usage',lambda *a,**k:'test')
    seen=provider(monkeypatch)
    query=AssistantQuery(message='weather',channel='telegram',private_recall=True)
    context={'data':{},'tools_used':[],'private_evidence':[]}
    reply=coach.smart_coach_reply(session,query,context,settings)
    assert len(seen)==1 and 'https://example.com/weather' in reply
    assert 'proposed_action' not in context
    assert 'search_public_web' in context['tools_used']
    parsed_calls.clear()
    def browser_parse(**kw):
        assert 'search_public_web' not in {t['name'] for t in kw['tools']}
        return NS(output=[],usage=None,output_parsed=NS(reply='No web tool here.',proposal=None))
    monkeypatch.setattr(coach,'OpenAI',lambda **kw:NS(responses=NS(parse=browser_parse)))
    coach.smart_coach_reply(session,AssistantQuery(message='weather'),{'data':{},'tools_used':[]},settings)
