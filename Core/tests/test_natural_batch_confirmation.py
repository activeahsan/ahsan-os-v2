"""Actual application confirmations, with no model or provider access."""
from datetime import timedelta
import json
import pytest
from sqlalchemy import select, func
from ahsan_os.models import CoachAction, Commitment, ProjectionOutbox, Event, XPLedger, utc_now
from ahsan_os.schemas import Interpretation, ExtractedCommitment
from ahsan_os.services.telegram_actions import preview_action, handle_confirmation, action_data
from ahsan_os.services.telegram_delivery import queue_private_reply
from ahsan_os.services.conversation_history import store_private_turn

TEXT='Confirmed all of them but no time schedule is required'


def preview(session,settings,*,scheduled=False):
    settings.telegram_natural_batch_confirmation_enabled=True
    start=utc_now()+timedelta(days=1)
    parts=[ExtractedCommitment(title='Synthetic task '+str(i),pillar='personal',
        scheduled_start=start+timedelta(hours=i) if scheduled else None,
        scheduled_end=start+timedelta(hours=i,minutes=20) if scheduled else None) for i in range(2)]
    action,text=preview_action(session,settings,'synthetic-batch',Interpretation(
        event_type='plan.commitment',intent='action',privacy_class='non_sensitive',commitments=parts))
    store_private_turn(session,settings,'synthetic-batch','user','Two synthetic personal tasks')
    store_private_turn(session,settings,'synthetic-batch','assistant',text)
    job=queue_private_reply(session,settings,'synthetic-batch',text)
    job.status='completed';job.completed_at=utc_now();job.payload={**job.payload,'message_ids':[77]}
    action.proposal={**action.proposal,'preview_delivery_job_id':job.job_id}
    session.commit()
    return action


def test_exact_natural_confirmation_creates_one_batch_without_new_preview(session,settings):
    action=preview(session,settings)
    result=handle_confirmation(session,settings,TEXT,{'reply_to_message':{'message_id':77}})
    session.commit()
    assert 'unscheduled' in result and action.status=='completed'
    assert session.scalar(select(func.count()).select_from(Commitment))==2
    assert session.scalar(select(func.count()).select_from(CoachAction).where(CoachAction.action_type=='telegram_change'))==1
    assert not session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.target=='calendar'))
    assert not session.scalar(select(XPLedger))
    retry=handle_confirmation(session,settings,TEXT,{'reply_to_message':{'message_id':77}})
    assert 'already confirmed' in retry
    assert session.scalar(select(func.count()).select_from(Commitment))==2


def test_removing_existing_times_requires_one_revised_preview(session,settings):
    old=preview(session,settings,scheduled=True)
    result=handle_confirmation(session,settings,TEXT,{'reply_to_message':{'message_id':77}},source_id='revised-batch')
    session.commit()
    assert 'changes the batch' in result and old.status=='superseded'
    assert not session.scalar(select(Commitment))
    new=session.scalar(select(CoachAction).where(CoachAction.idempotency_key=='revised-batch'))
    assert all(not i['parameters'].get('start') and not i['parameters'].get('end') for i in action_data(new,settings)['parameters']['items'])
    assert len(list(session.scalars(select(CoachAction).where(CoachAction.action_type=='telegram_change'))))==2


@pytest.mark.parametrize('case',['wrong_reply','foreign_delivery','expired','changed_policy','tampered','forwarded'])
def test_invalid_confirmation_does_not_execute(session,settings,case):
    action=preview(session,settings)
    message={'reply_to_message':{'message_id':77}}
    if case=='wrong_reply':message['reply_to_message']['message_id']=999
    if case=='foreign_delivery':session.get(ProjectionOutbox,action.proposal['preview_delivery_job_id']).user_id='another-owner'
    if case=='expired':action.proposal={**action.proposal,'expires_at':(utc_now()-timedelta(minutes=1)).isoformat()}
    if case=='changed_policy':action.proposal={**action.proposal,'policy_fingerprint':'wrong'}
    if case=='tampered':action.proposal={**action.proposal,'fingerprint':'wrong'}
    if case=='forwarded':message['forward_origin']={'type':'user'}
    session.commit()
    result=handle_confirmation(session,settings,TEXT,message)
    assert result and not session.scalar(select(Commitment))


def test_implicit_confirmation_requires_uninterrupted_preview_context(session,settings):
    preview(session,settings)
    assert 'unscheduled' in handle_confirmation(session,settings,TEXT)


def test_interruption_blocks_implicit_confirmation(session,settings):
    preview(session,settings)
    # New independent conversation breaks implicit authority.
    store_private_turn(session,settings,'interruption','user','Another question')
    session.commit()
    assert 'exact batch preview' in handle_confirmation(session,settings,TEXT)
    assert not session.scalar(select(Commitment))


@pytest.mark.asyncio
async def test_real_telegram_ingress_accepts_confirmation_without_model(session,settings,monkeypatch):
    from ahsan_os.crypto import generate_keypair
    from ahsan_os.services.telegram import process_telegram_update
    from ahsan_os.services.telegram_delivery import reply_text
    action=preview(session,settings)
    _,settings.worker_public_key=generate_keypair()
    monkeypatch.setattr('ahsan_os.services.ai.AIInterpreter.interpret',lambda *a,**kw:pytest.fail('Confirmation must not require model reinterpretation'))
    raw={'update_id':9900,'message':{'message_id':99,'date':int(utc_now().timestamp()),'from':{'id':12345},
        'chat':{'id':12345,'type':'private'},'text':TEXT,'reply_to_message':{'message_id':77}}}
    result=await process_telegram_update(session,settings,json.dumps(raw).encode())
    assert result.get('action_reply') and session.get(CoachAction,action.action_id).status=='completed'
    reply=reply_text(session.get(ProjectionOutbox,result['delivery_job_id']),settings)
    assert 'unscheduled' in reply and len(list(session.scalars(select(Commitment))))==2
    await process_telegram_update(session,settings,json.dumps(raw).encode())
    assert len(list(session.scalars(select(Commitment))))==2
