from ahsan_os.services import costs
from ahsan_os.services.ai import AIInterpreter
from ahsan_os.services.conversation import social_fallback


def test_paid_ai_disabled_even_with_old_key(session,settings,monkeypatch):
    settings.openai_api_enabled=False;settings.openai_api_key='synthetic-unused-key'
    monkeypatch.setattr('ahsan_os.services.ai.OpenAI',lambda **kwargs:(_ for _ in ()).throw(AssertionError('No provider')))
    assert AIInterpreter(settings).client is None
    assert not costs.analysis_allowed(session,settings,essential=True)
    assert costs.reserve_openai_usage(session,settings,input_bound=100,output_bound=100,operation='synthetic') is None
    reply=social_fallback({'conversation_kind':'greeting'},'not_configured')
    assert 'Paid AI is off' in reply and 'ChatGPT' in reply


def test_retired_connections_keep_history(settings):
    from ahsan_os.models import ConnectionStatus,utc_now
    from ahsan_os.services.connections import connection_snapshot
    row=ConnectionStatus(integration='windows_worker',status='healthy',last_success_at=utc_now(),details={},manual_intervention_required=False)
    result=connection_snapshot(row,settings)
    assert result['status']=='disabled' and result['details']['retired']
    assert row.status=='healthy' and result['last_success_at']
