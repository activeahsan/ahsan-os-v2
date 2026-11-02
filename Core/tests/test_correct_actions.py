"""Deidentified incident sequences through actual ingress. No live model/provider."""
import base64
import json
from datetime import timedelta
from sqlalchemy import select,func
import pytest
from ahsan_os.models import Commitment,CoachAction,Event,ProjectionOutbox,XPLedger,utc_now
from ahsan_os.schemas import Interpretation,ExtractedCommitment,TurnAction
from ahsan_os.services.telegram import process_telegram_update
from ahsan_os.services.telegram_actions import preview_action,action_data
from ahsan_os.services.telegram_delivery import reply_text
from ahsan_os.services.conversation_history import decrypt_history
from ahsan_os.services.actions import execute_typed_action
from test_conversational_notes import cloud,update
from test_reliable_telegram import item


@pytest.fixture(autouse=True)
def enable_operation_state(settings):
    settings.telegram_operation_state_enabled=True


def deliver(session):
    jobs=list(session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.target=='telegram',ProjectionOutbox.status=='pending')))
    for j in jobs:
        j.status='completed';j.completed_at=utc_now();j.payload={**j.payload,'message_ids':[10000+len(jobs)+int(j.created_at.timestamp()*1000000)%100000000]}
    session.commit()


async def say(session,settings,content,uid,**extra):
    raw=update(content,uid=uid,mid=uid)
    raw['message']['date']=1792100000
    raw['message'].update(extra)
    result=await process_telegram_update(session,settings,json.dumps(raw).encode())
    job=session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.target=='telegram').order_by(ProjectionOutbox.created_at.desc()).limit(1))
    reply=reply_text(job,settings) if job else ''
    deliver(session)
    return result,reply


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['Okay mark shower as complete','Mark the shower as complete',"I have completed ‘take a shower’",'I actually took a shower and attached a photo'])
async def test_explicit_completion_does_not_create(session,cloud,text):
    row=item(session,cloud,'Take a shower');session.commit()
    _,reply=await say(session,cloud,text,12000)
    assert row.status=='completed'
    assert session.scalar(select(func.count()).select_from(Commitment))==1
    assert session.scalar(select(func.count()).select_from(XPLedger))==1
    assert 'self-reported' in reply and 'preview' not in reply
    await say(session,cloud,text,12000)
    assert session.scalar(select(func.count()).select_from(XPLedger))==1


@pytest.mark.asyncio
async def test_photo_caption_is_self_report_without_image_inference(session,cloud):
    row=item(session,cloud,'Take a shower');session.commit()
    await say(session,cloud,'',12001,text=None,caption='I actually took a shower',photo=[{'file_id':'not-downloaded'}])
    assert row.status=='completed'
    assert session.get(Event,row.evidence_event_id).payload['evidence_kind']=='self_reported'


@pytest.mark.asyncio
@pytest.mark.parametrize('selection',['Second one','the newer one','the older one'])
async def test_selection_survives_unrelated_exchange(session,cloud,selection):
    a=item(session,cloud,'Take a shower');b=Commitment(event_id=a.event_id,title=a.title,pillar='personal',status='confirmed')
    session.add(b);session.flush();a.created_at=utc_now()-timedelta(hours=1);session.commit()
    _,reply=await say(session,cloud,'Mark shower as complete',12002)
    assert 'Which exact record' in reply and a.status!='completed' and b.status!='completed'
    await say(session,cloud,'hello',12003)
    _,reply=await say(session,cloud,selection,12004)
    chosen=a if 'older' in selection else b
    assert chosen.status=='completed' and 'self-reported' in reply
    assert (b if chosen==a else a).status!='completed'
    assert session.scalar(select(func.count()).select_from(Commitment))==2


@pytest.mark.asyncio
async def test_complete_then_other_remove_and_truthful_status(session,cloud):
    a=item(session,cloud,'Take a shower');b=Commitment(event_id=a.event_id,title=a.title,pillar='personal',status='confirmed')
    session.add(b);session.commit()
    await say(session,cloud,'Mark shower as complete',12005)
    await say(session,cloud,'first one',12006)
    _,preview=await say(session,cloud,'Remove the other shower commitment',12007)
    assert 'Remove commitment' in preview and not b.archived_at
    await say(session,cloud,'Confirm',12008)
    assert b.archived_at and not a.archived_at and a.status=='completed'
    _,reply=await say(session,cloud,'Did removal fail?',12009)
    assert 'receipt confirms' in reply and 'different item' in reply
    assert session.scalar(select(func.count()).select_from(Commitment))==2


@pytest.mark.asyncio
async def test_delegated_duplicate_choice_is_atomic_batch(session,cloud):
    a=item(session,cloud,'Take a shower');b=Commitment(event_id=a.event_id,title=a.title,pillar='personal',status='confirmed')
    session.add(b);session.flush();a.created_at=utc_now()-timedelta(hours=2);session.commit()
    _,preview=await say(session,cloud,'Take any one, mark it complete, and delete the other',12010)
    action=session.scalar(select(CoachAction).where(CoachAction.action_type=='telegram_change'))
    data=action_data(action,cloud)
    assert [i['operation'] for i in data['parameters']['items']]==['commitment_complete','commitment_remove']
    assert [i['parameters']['commitment_id'] for i in data['parameters']['items']]==[a.commitment_id,b.commitment_id]
    assert not a.evidence_event_id and not b.archived_at
    await say(session,cloud,'Confirm',12011)
    assert a.status=='completed' and b.archived_at
    assert session.scalar(select(func.count()).select_from(XPLedger))==1
    # Lost acknowledgement retries cannot repeat canonical effects.
    await say(session,cloud,'Confirm',12011)
    assert session.scalar(select(func.count()).select_from(XPLedger))==1


def test_mixed_batch_failure_rolls_back_completion(session,cloud):
    a=item(session,cloud,'Synthetic pair');b=Commitment(event_id=a.event_id,title=a.title,pillar='personal')
    session.add(b);session.commit()
    with pytest.raises(ValueError):
        execute_typed_action(session,cloud,'commitment_batch',{'items':[
            {'operation':'commitment_complete','parameters':{'commitment_id':a.commitment_id,'revision':1}},
            {'operation':'commitment_remove','parameters':{'commitment_id':b.commitment_id,'revision':999}}]},'synthetic-batch',True)
    session.expire_all()
    assert a.status!='completed' and not b.archived_at
    assert session.scalar(select(func.count()).select_from(XPLedger))==0


@pytest.mark.parametrize('requested',['commitment_complete','complete','commitment_remove','unknown_operation','commitment_reschedule'])
def test_existing_operation_never_falls_back_to_creation(session,cloud,requested):
    parts=[ExtractedCommitment(title='Synthetic task',pillar='personal') for _ in range(2)]
    action,reply=preview_action(session,cloud,'wrong-op',Interpretation(event_type='completion.verified',intent='action',
        privacy_class='non_sensitive',requested_action=requested,commitments=parts))
    assert action is None
    assert session.scalar(select(func.count()).select_from(Commitment))==0
    assert not session.scalar(select(CoachAction).where(CoachAction.action_type=='telegram_change'))


@pytest.mark.asyncio
async def test_feedback_cannot_become_activity_when_ai_unavailable(session,cloud):
    await say(session,cloud,"Don't lie to me and hallucinate",12012)
    assert session.scalar(select(func.count()).select_from(Event))==0
    assert session.scalar(select(func.count()).select_from(XPLedger))==0


@pytest.mark.asyncio
async def test_stale_selection_does_not_switch_target(session,cloud):
    a=item(session,cloud,'Take a shower');b=Commitment(event_id=a.event_id,title=a.title,pillar='personal')
    session.add(b);session.commit()
    await say(session,cloud,'Mark shower as complete',12013)
    b.revision+=1;session.commit()
    _,reply=await say(session,cloud,'Second one',12014)
    assert 'changed' in reply and b.status!='completed' and a.status!='completed'


@pytest.mark.asyncio
async def test_typed_compound_completion_and_new_plan(session,cloud,monkeypatch):
    a=item(session,cloud,'Take a shower');session.commit()
    text='I finished showering. Mood 7 energy 6 stress 3. Plan to read tomorrow.'
    from ahsan_os.services.ai import AIInterpretationResult
    monkeypatch.setattr('ahsan_os.services.ai.AIInterpreter.interpret',lambda *a,**k:AIInterpretationResult(
        Interpretation(event_type='completion.verified',intent='action',privacy_class='non_sensitive',
            actions=[TurnAction(operation='commitment_complete',source_span='I finished showering.',target='shower')],
            commitments=[ExtractedCommitment(title='Read tomorrow',pillar='learning')]),degraded=False))
    _,reply=await say(session,cloud,text,12015)
    assert a.status=='completed' and 'mood 7/10' in reply
    action=session.scalar(select(CoachAction).where(CoachAction.action_type=='telegram_change'))
    assert action_data(action,cloud)['operation']=='commitment_create'
    assert session.scalar(select(func.count()).select_from(Commitment))==1


def test_actual_historical_interval_does_not_book_calendar(session,cloud):
    a=item(session,cloud,'Synthetic past task');session.commit()
    end=utc_now()-timedelta(hours=2);start=end-timedelta(minutes=15)
    result=execute_typed_action(session,cloud,'commitment_complete',{'commitment_id':a.commitment_id,'revision':1,
        'actual_start':start.isoformat(),'actual_end':end.isoformat()},'actual-interval',True)
    evidence=session.get(Event,result['event_id'])
    assert evidence.payload['time_precision']=='interval' and evidence.payload['actual_interval']['timezone']=='Asia/Karachi'
    assert ensure(evidence.occurred_at_utc)==end
    assert not session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.target=='calendar'))


def ensure(value):
    from ahsan_os.operational_time import ensure_aware
    return ensure_aware(value)


def test_reminder_tool_is_readonly_owner_scoped_and_reports_delivery(session,cloud):
    from ahsan_os.services.assistant_tools import execute_read_tool
    from ahsan_os.services.scheduler_state import occurrence
    day=utc_now().astimezone(__import__('zoneinfo').ZoneInfo('Asia/Karachi')).date()
    record=occurrence(session,cloud,'test-daily',utc_now(),kind='morning',timezone_name='Asia/Karachi')
    record.status='suppressed';record.detail={**record.detail,'reason':'rest_day'};session.commit()
    result=execute_read_tool(session,cloud,'get_reminder_status',{'date_from':day.isoformat(),'date_to':day.isoformat()},private_authorized=True)
    assert result['decisions'][0]['reason']=='rest_day'
    assert result['decisions'][0]['provider_receipt_observed'] is False
    assert session.scalar(select(func.count()).select_from(Event))==0


@pytest.mark.asyncio
@pytest.mark.parametrize('guard',['expired','wrong_reply','forwarded','revoked','legacy','changed_target'])
async def test_literal_confirmation_preserves_all_bindings(session,cloud,guard):
    a=item(session,cloud,'Take a shower');b=Commitment(event_id=a.event_id,title=a.title,pillar='personal')
    session.add(b);session.commit()
    await say(session,cloud,'Take any one, mark it complete, and delete the other',12100)
    action=session.scalar(select(CoachAction).where(CoachAction.action_type=='telegram_change'))
    extra={}
    if guard=='expired':action.proposal={**action.proposal,'expires_at':(utc_now()-timedelta(seconds=1)).isoformat()}
    elif guard=='wrong_reply':extra={'reply_to_message':{'message_id':999999}}
    elif guard=='forwarded':extra={'forward_origin':{'type':'user','sender_user':{'id':999}}}
    elif guard=='revoked':
        from ahsan_os.services.permissions import save_policy
        save_policy(session,cloud,{'explicit_logging':False},1)
    elif guard=='legacy':action.proposal={k:v for k,v in action.proposal.items() if k!='operation_contract'}
    else:b.revision+=1
    session.commit()
    await say(session,cloud,'Confirm',12101,**extra)
    session.expire_all()
    assert a.status!='completed' and not b.archived_at
    assert session.scalar(select(func.count()).select_from(XPLedger))==0


@pytest.mark.asyncio
async def test_repeated_remove_retains_preview_and_original_expiry(session,cloud):
    row=item(session,cloud,'Synthetic errand');session.commit()
    await say(session,cloud,'Remove Synthetic errand',12102)
    action=session.scalar(select(CoachAction).where(CoachAction.action_type=='telegram_change'))
    expiry=action.proposal['expires_at']
    await say(session,cloud,'Remove it',12103)
    assert session.query(CoachAction).filter_by(action_type='telegram_change').count()==1
    assert action.proposal['expires_at']==expiry
    await say(session,cloud,'Confirm',12104)
    assert row.archived_at


@pytest.mark.asyncio
async def test_completion_date_question_retains_the_selected_record(session,cloud):
    row=item(session,cloud,'Take a shower',old=True);session.commit()
    _,reply=await say(session,cloud,'Mark shower as complete',12105)
    assert 'When did you complete' in reply and row.status!='completed'
    await say(session,cloud,'Yesterday',12106)
    assert row.status=='completed' and session.query(Commitment).count()==1


@pytest.mark.asyncio
async def test_old_mixed_batch_gets_date_before_preview(session,cloud):
    a=item(session,cloud,'Take a shower',old=True);b=Commitment(event_id=a.event_id,title=a.title,pillar='personal')
    session.add(b);session.commit()
    _,reply=await say(session,cloud,'Take any one, mark it complete, and delete the other',12107)
    assert 'actual completion date' in reply and not session.query(CoachAction).filter_by(action_type='telegram_change').count()
    await say(session,cloud,'Yesterday',12108)
    assert session.query(CoachAction).filter_by(action_type='telegram_change').count()==1
    await say(session,cloud,'Confirm',12109)
    assert a.status=='completed' and b.archived_at


@pytest.mark.asyncio
async def test_forwarded_completion_is_not_owner_authority(session,cloud):
    row=item(session,cloud,'Take a shower');session.commit()
    await say(session,cloud,'Mark shower as complete',12110,forward_origin={'type':'user','sender_user':{'id':999}})
    assert row.status!='completed' and session.query(XPLedger).count()==0


@pytest.mark.asyncio
async def test_quoted_model_action_cannot_authorize_completion(session,cloud,monkeypatch):
    row=item(session,cloud,'Take a shower');session.commit()
    from ahsan_os.services.ai import AIInterpretationResult
    span='I finished showering.'
    monkeypatch.setattr('ahsan_os.services.ai.AIInterpreter.interpret',lambda *a,**k:AIInterpretationResult(
        Interpretation(event_type='casual.message',intent='action',privacy_class='sensitive',
            actions=[TurnAction(operation='commitment_complete',target='shower',source_span=span)])))
    await say(session,cloud,'Someone wrote “'+span+'”',12111)
    assert row.status!='completed' and session.query(XPLedger).count()==0


@pytest.mark.asyncio
async def test_repeated_creation_request_keeps_preview_identity(session,cloud,monkeypatch):
    from ahsan_os.services.ai import AIInterpretationResult
    monkeypatch.setattr('ahsan_os.services.ai.AIInterpreter.interpret',lambda *a,**k:AIInterpretationResult(
        Interpretation(event_type='plan.commitment',intent='action',privacy_class='sensitive',
            requested_action='commitment_create',commitments=[ExtractedCommitment(title='Synthetic reading',pillar='learning')])))
    await say(session,cloud,'Plan to read today',12112)
    action=session.scalar(select(CoachAction).where(CoachAction.action_type=='telegram_change'))
    expires=action.proposal['expires_at'];identity=action.action_id
    await say(session,cloud,'Plan to read today',12113)
    assert session.query(CoachAction).filter_by(action_type='telegram_change').count()==1
    assert action.action_id==identity and action.proposal['expires_at']==expires
    await say(session,cloud,'Confirm',12114)
    assert session.query(Commitment).count()==1


@pytest.mark.asyncio
async def test_reminder_skip_uses_current_guarded_preview(session,cloud,monkeypatch):
    from ahsan_os.services.telegram_actions import handle_commitment_reply
    from ahsan_os.services.permissions import policy_fingerprint
    row=item(session,cloud,'Synthetic reminder task');session.commit()
    monkeypatch.setattr('ahsan_os.services.telegram_actions.reminder_target',lambda *a:row)
    reply=handle_commitment_reply(session,cloud,{},'Skip','skip-source','Asia/Karachi')
    action=session.scalar(select(CoachAction).where(CoachAction.action_type=='telegram_change'))
    assert action.proposal['operation_contract']==1
    assert action.proposal['policy_fingerprint']==policy_fingerprint(session,cloud)
    assert action_data(action,cloud)['operation']=='commitment_cancel'
    assert 'Nothing changed yet' in reply and row.status!='cancelled'


def test_completion_tool_disabled_by_rollout_switch(session,cloud):
    from ahsan_os.services.assistant_actions import preview_structured
    row=item(session,cloud,'Synthetic guarded task');session.commit()
    cloud.telegram_operation_state_enabled=False
    reply=preview_structured(session,cloud,'disabled-source','Mark it done',
        {'operation':'commitment_complete','target_id':row.commitment_id})
    assert 'not enabled' in reply and row.status!='completed'
    assert session.query(XPLedger).count()==0


def test_typed_compound_negated_report_cannot_complete(session,cloud):
    from ahsan_os.services.commitment_dialogue import handle
    first=item(session,cloud,'Synthetic first task');second=item(session,cloud,'Synthetic second task');session.commit()
    text='I did not finish the first task. I finished the second task.'
    reply=handle(session,cloud,{},text,'negated-compound','Asia/Karachi',actions=[
        TurnAction(operation='commitment_complete',target=first.commitment_id,source_span='I did not finish the first task.'),
        TurnAction(operation='commitment_complete',target=second.commitment_id,source_span='I finished the second task.')])
    assert first.status!='completed' and second.status=='completed'
    assert session.query(Commitment).count()==2 and session.query(XPLedger).count()==1
