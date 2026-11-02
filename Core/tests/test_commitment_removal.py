from datetime import datetime,timezone
from sqlalchemy import select
import pytest
from ahsan_os.models import Commitment,Event,ProjectionOutbox,CalendarLink,XPLedger
from ahsan_os.schemas import EventCreate
from ahsan_os.services.event_store import create_event,queue_projection
from ahsan_os.services.actions import execute_typed_action,ActionConflict
from ahsan_os.services.commitment_removal import removed_records
from ahsan_os.services.dashboard import commitment_records
from ahsan_os.services.telegram_actions import removal_request,handle_confirmation
from ahsan_os.services.assistant_actions import change_requested


def item(session,settings,title='Mistaken family errand'):
    e,_=create_event(session,EventCreate(source='synthetic',source_event_id=title,event_type='plan.commitment',
        occurred_at_utc=datetime.now(timezone.utc),source_timezone='Asia/Karachi',operational_timezone='Asia/Karachi',
        privacy_class='non_sensitive',payload={'status':'planned','pillar':'personal'},confidence=1),settings)
    row=Commitment(event_id=e.event_id,title=title,pillar='personal',status='proposed')
    session.add(row);session.flush();return row


def test_remove_is_recoverable_no_completion_or_xp_and_retries_once(session,settings):
    row=item(session,settings);prior_status=row.status
    payload={'commitment_id':row.commitment_id,'revision':row.revision}
    first=execute_typed_action(session,settings,'commitment_remove',payload,'remove-first',True)
    second=execute_typed_action(session,settings,'commitment_remove',payload,'remove-second',True)
    assert first==second and row.archived_at and row.status==prior_status and row.revision==2
    assert not commitment_records(session,settings) and len(removed_records(session,settings))==1
    assert session.query(XPLedger).count()==0
    assert session.query(Event).filter_by(event_type='commitment.removed').count()==1
    execute_typed_action(session,settings,'commitment_restore',{'commitment_id':row.commitment_id,'revision':2},'restore',True)
    assert row.archived_at is None and row.revision==3 and row.status==prior_status
    assert not removed_records(session,settings)


def test_remove_requires_confirmation_current_revision_and_owner(session,settings):
    row=item(session,settings)
    with pytest.raises(ValueError):execute_typed_action(session,settings,'commitment_remove',{'commitment_id':row.commitment_id,'revision':1},'a',False)
    with pytest.raises(ActionConflict):execute_typed_action(session,settings,'commitment_remove',{'commitment_id':row.commitment_id,'revision':2},'b',True)
    other=settings.model_copy(update={'user_id':'synthetic-other'})
    with pytest.raises(ValueError):execute_typed_action(session,other,'commitment_remove',{'commitment_id':row.commitment_id,'revision':1},'c',True)
    assert not row.archived_at


def test_linked_calendar_removal_stops_pending_jobs_but_only_queues_cancel(session,settings):
    row=item(session,settings)
    session.add(CalendarLink(commitment_id=row.commitment_id,calendar_id='synthetic-calendar',google_event_id='synthetic-event'))
    reminder=queue_projection(session,event_id=row.event_id,user_id=settings.user_id,target='telegram',job_type='test',
        payload={'commitment_id':row.commitment_id},dedupe_key='reminder')
    upsert=queue_projection(session,event_id=row.event_id,user_id=settings.user_id,target='calendar',job_type='calendar_upsert',
        payload={'commitment_id':row.commitment_id},dedupe_key='upsert')
    result=execute_typed_action(session,settings,'commitment_remove',{'commitment_id':row.commitment_id,'revision':1},'r',True)
    assert reminder.status==upsert.status=='cancelled'
    cancel=session.get(ProjectionOutbox,result['delivery_job_id'])
    assert cancel.job_type=='calendar_cancel' and cancel.payload['removal_revision']==2
    assert 'queued' in result['message'] and 'no XP' in result['message']


def test_telegram_delete_exact_title_is_preview_then_confirm(session,settings):
    row=item(session,settings)
    assert change_requested('Please remove this commitment')
    preview=removal_request(session,settings,{},'/delete Mistaken family errand','tg-remove')
    assert row.title in preview and 'Nothing changed yet' in preview and not row.archived_at
    receipt=handle_confirmation(session,settings,'confirm')
    assert 'Removed' in receipt and row.archived_at and session.query(XPLedger).count()==0
    assert 'Restore commitment' in removal_request(session,settings,{},'restore Mistaken family errand','tg-restore')
    assert 'Restored' in handle_confirmation(session,settings,'confirm')
    assert not row.archived_at


def test_ambiguous_delete_does_not_choose_first_match(session,settings):
    a=item(session,settings,'Errand one');b=item(session,settings,'Errand two')
    assert 'Which exact' in removal_request(session,settings,{},'/delete Errand','ambiguous')
    assert not a.archived_at and not b.archived_at


@pytest.mark.parametrize('restore_before_delivery',[False,True])
def test_worker_cancels_removed_calendar_but_not_restored_item(session,settings,monkeypatch,restore_before_delivery):
    from sqlalchemy.orm import Session
    from ahsan_os import worker
    import ahsan_os.connectors.google as google
    row=item(session,settings)
    session.add(CalendarLink(commitment_id=row.commitment_id,calendar_id='synthetic-calendar',google_event_id='synthetic-event'))
    result=execute_typed_action(session,settings,'commitment_remove',{'commitment_id':row.commitment_id,'revision':1},'remove',True)
    if restore_before_delivery:execute_typed_action(session,settings,'commitment_restore',{'commitment_id':row.commitment_id,'revision':2},'restore',True)
    session.commit();calls=[]
    monkeypatch.setattr(worker,'SessionLocal',lambda:Session(session.get_bind()))
    monkeypatch.setattr(worker,'get_settings',lambda:settings)
    monkeypatch.setattr(google,'cancel_calendar_event',lambda *a:calls.append('cancel'))
    assert worker.process_one_job()
    assert calls==([] if restore_before_delivery else ['cancel'])
    session.expire_all();job=session.get(ProjectionOutbox,result['delivery_job_id'])
    assert job.status==('cancelled' if restore_before_delivery else 'completed')
