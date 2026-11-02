"""Cross-version incident probes: identical provider-free inputs for both builds."""
import json
import pytest
from sqlalchemy import select,func
from ahsan_os.models import Commitment,CoachAction,Event,XPLedger
from ahsan_os.schemas import Interpretation,ExtractedCommitment
from ahsan_os.services.ai import AIInterpretationResult
from ahsan_os.services.telegram import process_telegram_update
from ahsan_os.services.telegram_actions import preview_action
from test_conversational_notes import cloud,update
from test_reliable_telegram import item


@pytest.fixture(autouse=True)
def configure_operations(settings,monkeypatch):
    if hasattr(settings,'telegram_operation_state_enabled'):settings.telegram_operation_state_enabled=True
    def scripted(self,db,text,**kw):
        if text.startswith("Don't lie"):
            return AIInterpretationResult(Interpretation(event_type='casual.message',intent='log',privacy_class='sensitive'))
        return AIInterpretationResult(Interpretation(event_type='completion.verified',intent='action',
            requested_action='commitment_complete',privacy_class='non_sensitive',
            commitments=[ExtractedCommitment(title='Take a shower',pillar='personal')]))
    monkeypatch.setattr('ahsan_os.services.ai.AIInterpreter.interpret',scripted)


async def process(db,s,text,uid=15000,**extra):
    raw=update(text,uid=uid,mid=uid);raw['message'].update(extra)
    return await process_telegram_update(db,s,json.dumps(raw).encode())


@pytest.mark.asyncio
async def test_incident_mark_done_preserves_identity(session,cloud):
    row=item(session,cloud,'Take a shower');session.commit()
    await process(session,cloud,'Okay mark shower as complete')
    assert row.status=='completed'
    assert session.query(Commitment).count()==1 and session.query(XPLedger).count()==1


@pytest.mark.asyncio
async def test_incident_caption_is_owner_report(session,cloud):
    row=item(session,cloud,'Take a shower');session.commit()
    await process(session,cloud,None,caption='I actually took a shower',photo=[{'file_id':'synthetic'}])
    assert row.status=='completed' and session.query(Commitment).count()==1


@pytest.mark.asyncio
async def test_incident_ambiguous_completion_never_previews_creation(session,cloud):
    a=item(session,cloud,'Take a shower');session.add(Commitment(event_id=a.event_id,title=a.title,pillar='personal'));session.commit()
    await process(session,cloud,"I have completed ‘take a shower’")
    assert session.query(Commitment).count()==2
    assert not session.scalar(select(CoachAction).where(CoachAction.action_type=='telegram_change'))


@pytest.mark.asyncio
async def test_incident_second_one_resolves_stored_order(session,cloud):
    a=item(session,cloud,'Take a shower');b=Commitment(event_id=a.event_id,title=a.title,pillar='personal')
    session.add(b);session.commit()
    await process(session,cloud,'Mark shower as complete')
    await process(session,cloud,'Second one',15001)
    assert b.status=='completed' and a.status!='completed'


@pytest.mark.asyncio
async def test_incident_feedback_not_activity(session,cloud):
    await process(session,cloud,"Don't lie to me and hallucinate")
    assert session.query(Event).count()==0 and session.query(XPLedger).count()==0


@pytest.mark.parametrize('requested',['complete','commitment_complete','commitment_remove','unexpected'])
def test_incident_noncreation_cannot_default_to_create(session,cloud,requested):
    action,_=preview_action(session,cloud,'synthetic-probe',Interpretation(event_type='completion.verified',intent='action',
        requested_action=requested,privacy_class='non_sensitive',commitments=[ExtractedCommitment(title='Synthetic',pillar='personal')]))
    assert action is None


def test_existing_natural_batch_repair_is_preserved(session,cloud):
    from test_natural_batch_confirmation import preview,TEXT
    from ahsan_os.services.telegram_actions import handle_confirmation
    preview(session,cloud)
    result=handle_confirmation(session,cloud,TEXT,{'reply_to_message':{'message_id':77}})
    assert 'unscheduled' in result and session.query(Commitment).count()==2
