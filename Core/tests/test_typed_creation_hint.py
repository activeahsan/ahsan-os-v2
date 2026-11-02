"""Operation routing regressions, not a measured improvement in Luna accuracy."""
import pytest
from ahsan_os.schemas import Interpretation,TurnAction,ExtractedCommitment
from ahsan_os.services.telegram_actions import normalized_creation_hint,preview_action
from ahsan_os.models import Commitment,XPLedger
from sqlalchemy import select,func
from test_conversational_notes import cloud


def interpretation(span='Create Read book',requested='Create a commitment for the requested activity',operation='commitment_create'):
    return Interpretation(event_type='plan.learning',intent='action',requested_action=requested,privacy_class='non_sensitive',
        commitments=[ExtractedCommitment(title='Read book',pillar='learning',status='proposed')],
        actions=[TurnAction(operation=operation,source_span=span,target='Read book')])


def test_typed_creation_with_explanatory_requested_action_prepares_only(session,settings):
    value=normalized_creation_hint(interpretation(),'Create Read book',{})
    assert value.requested_action=='commitment_create'
    action,reply=preview_action(session,settings,'synthetic-creation-hint',value)
    assert action is not None and action.status=='proposed'
    assert session.scalar(select(func.count()).select_from(Commitment))==0
    assert session.scalar(select(func.count()).select_from(XPLedger))==0


@pytest.mark.parametrize('text,span,requested,operation,message',[
    ('Create Read book','Create Read book','commitment_complete','commitment_create',{}),
    ('Create Read book','Create Read book','explanatory text','commitment_remove',{}),
    ('Do not create Read book','Do not create Read book','explanatory text','commitment_create',{}),
    ('"Create Read book"','Create Read book','explanatory text','commitment_create',{}),
    ('Create Read book','Create Read book','explanatory text','commitment_create',{'forward_origin':{}}),
    ('Read book is done','Read book is done','explanatory text','commitment_create',{}),
])
def test_no_normalization_of_conflicting_negated_quoted_or_completion_requests(text,span,requested,operation,message):
    value=interpretation(span,requested,operation)
    assert normalized_creation_hint(value,text,message).requested_action==requested


@pytest.mark.asyncio
async def test_compound_rating_and_typed_creation_through_real_ingress(session,settings,monkeypatch):
    from ahsan_os.models import CoachAction,DailyPulse
    from ahsan_os.crypto import generate_keypair
    from ahsan_os.services.ai import AIInterpretationResult
    from ahsan_os.services.telegram import process_telegram_update
    from test_conversational_notes import update
    import json
    _,settings.worker_public_key=generate_keypair()
    settings.telegram_operation_state_enabled=True
    monkeypatch.setattr('ahsan_os.services.ai.AIInterpreter.interpret',lambda *a,**kw:AIInterpretationResult(interpretation()))
    result=await process_telegram_update(session,settings,json.dumps(update('Energy 6. Create Read book')).encode())
    row=session.scalar(select(CoachAction).where(CoachAction.action_type=='telegram_change'))
    assert row is not None and row.status=='proposed'
    assert session.scalar(select(DailyPulse)).energy==6
    assert session.scalar(select(func.count()).select_from(Commitment))==0
    assert session.scalar(select(func.count()).select_from(XPLedger))==0


@pytest.mark.asyncio
async def test_journal_compound_creation_keeps_original_and_prepares_only(session,cloud,monkeypatch):
    from ahsan_os.models import CoachAction,Event
    from ahsan_os.services.ai import AIInterpretationResult
    from ahsan_os.services.telegram import process_telegram_update
    from test_conversational_notes import update
    import json
    cloud.telegram_operation_state_enabled=True;cloud.telegram_semantic_journals_enabled=True
    from ahsan_os.schemas import PrivacyClass
    value=interpretation().model_copy(update={'journal_entry':True,'privacy_class':PrivacyClass.SENSITIVE})
    monkeypatch.setattr('ahsan_os.services.ai.AIInterpreter.interpret',lambda *a,**kw:AIInterpretationResult(value))
    text='This is my evening check-in. I had a good day. Energy 6. Create Read book'
    await process_telegram_update(session,cloud,json.dumps(update(text)).encode())
    row=session.scalar(select(CoachAction).where(CoachAction.action_type=='telegram_change'))
    assert row is not None and row.status=='proposed'
    assert session.scalar(select(Event).where(Event.event_type=='journal.entry')) is not None
    assert session.scalar(select(func.count()).select_from(Commitment))==0
    assert session.scalar(select(func.count()).select_from(XPLedger))==0
