import json
from types import SimpleNamespace as NS
import httpx
import pytest
from openai import APITimeoutError
from sqlalchemy import select
from ahsan_os.crypto import generate_keypair
from ahsan_os.models import ProjectionOutbox,Event,JobRun
from ahsan_os.schemas import Interpretation
from ahsan_os.services import telegram
from ahsan_os.services.ai import AIInterpreter,InterpretationUnavailable
from ahsan_os.services.telegram_intake import enqueue_update,recovery_preview
from ahsan_os.services.telegram_delivery import reply_text


def update():
    return {'update_id':800,'message':{'message_id':801,'date':1792083600,
        'from':{'id':12345},'chat':{'id':12345,'type':'private'},
        'text':'I am describing my day and asking for a record check. '*30}}


def test_long_text_ack_is_durable_and_deduplicated(session,settings):
    raw=json.dumps(update()).encode()
    enqueue_update(session,settings,raw);enqueue_update(session,settings,raw)
    jobs=list(session.scalars(select(ProjectionOutbox).order_by(ProjectionOutbox.created_at)))
    assert len(jobs)==2 and jobs[0].target=='telegram' and jobs[1].target=='telegram_inbound'
    assert 'does not mean' in reply_text(jobs[0],settings)
    assert update()['message']['text'] not in json.dumps(jobs[0].payload)
    assert session.query(Event).count()==0


@pytest.mark.asyncio
async def test_long_text_timeout_gets_truthful_receipt_without_automatic_replay(session,settings,monkeypatch):
    _,settings.worker_public_key=generate_keypair()
    def timeout(*a,**kw):raise APITimeoutError(request=httpx.Request('POST','https://api.openai.com'))
    monkeypatch.setattr(AIInterpreter,'interpret',timeout)
    raw=json.dumps(update()).encode()
    result=await telegram.process_telegram_update(session,settings,raw)
    assert result['processing_unavailable']
    receipt=reply_text(session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.target=='telegram')),settings)
    assert 'timed out' in receipt and 'earlier completed steps may exist' in receipt
    assert 'blindly replay' in receipt and '🔒' not in receipt
    preview=recovery_preview(session,settings)
    assert preview[0]['saved_effects']=={'source_linked_events':0,'source_linked_pulses':0,'persisted_turn_plan':False}
    assert update()['message']['text'] not in json.dumps(preview)
    assert session.query(Event).count()==0


@pytest.mark.parametrize('message_length,output_bound',[(40,2000),(1500,6000)])
def test_interpretation_has_bounded_longer_timeout_without_changing_model(session,settings,message_length,output_bound):
    seen=[]
    def parse(**kw):
        seen.append(kw)
        return NS(output_parsed=Interpretation(event_type='casual.message',intent='chat',
            privacy_class='sensitive',assistant_reply='Synthetic response'),usage=None)
    interpreter=AIInterpreter(settings)
    interpreter.client=NS(responses=NS(parse=parse))
    from datetime import datetime,timezone
    interpreter.interpret(session,('A synthetic ordinary update. '*60)[:message_length],occurred_at=datetime.now(timezone.utc),source_timezone='Asia/Karachi')
    assert seen[0]['timeout']==90.0 and seen[0]['model']==settings.openai_model
    assert seen[0]['reasoning']=={'effort':'medium'} and seen[0]['max_output_tokens']==output_bound


def test_incomplete_interpretation_is_categorized_without_saving_a_plan(session,settings):
    interpreter=AIInterpreter(settings)
    interpreter.client=NS(responses=NS(parse=lambda **kw:NS(output_parsed=None,
        status='incomplete',incomplete_details=NS(reason='max_output_tokens'),usage=None)))
    from datetime import datetime,timezone
    with pytest.raises(InterpretationUnavailable) as exc:
        interpreter.interpret(session,'An ordinary update.',occurred_at=datetime.now(timezone.utc),source_timezone='Asia/Karachi')
    assert exc.value.failure_category=='interpretation_output_limit'
    assert session.query(Event).count()==0


@pytest.mark.asyncio
async def test_missing_structured_output_also_gets_a_failure_receipt(session,settings,monkeypatch):
    _,settings.worker_public_key=generate_keypair()
    def unavailable(*a,**kw):raise InterpretationUnavailable('interpretation_output_limit')
    monkeypatch.setattr(AIInterpreter,'interpret',unavailable)
    result=await telegram.process_telegram_update(session,settings,json.dumps(update()).encode())
    assert result['processing_unavailable']
    assert recovery_preview(session,settings)[0]['category']=='interpretation_output_limit'
    assert 'retained encrypted' in reply_text(session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.target=='telegram')),settings)
