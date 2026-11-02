"""Synthetic acceptance regressions for AOS-2026-10-15-v1.0. No providers."""
import json
from datetime import timedelta
from types import SimpleNamespace
import pytest
from sqlalchemy import select
from ahsan_os.crypto import generate_keypair, unseal
from ahsan_os.models import EncryptedEnvelope, Event, ProjectionOutbox, utc_now
from ahsan_os.schemas import DailyPulseIn
from ahsan_os.services.ai import AIInterpreter
from ahsan_os.services.behavioral import record_daily_pulse, context_load_for_date
from ahsan_os.services.pulse_state import effective_pulse
from ahsan_os.services.telegram_intake import enqueue_update
from ahsan_os.services.telegram_delivery import reply_text


def test_multiple_unscheduled_commitments_preview_confirm_once(session,settings):
    from ahsan_os.schemas import Interpretation, ExtractedCommitment
    from ahsan_os.services.telegram_actions import preview_action,handle_confirmation
    from ahsan_os.models import Commitment
    interpretation=Interpretation(event_type='commitment.proposed',intent='log',privacy_class='non_sensitive',
        safe_summary='Two plans',assistant_reply='Preview only',commitments=[
            ExtractedCommitment(title='Collect passport',pillar='personal'),
            ExtractedCommitment(title='Visit book festival',pillar='personal')])
    action,text=preview_action(session,settings,'batch',interpretation)
    assert 'not saved yet' in text and session.query(Commitment).count()==0
    receipt=handle_confirmation(session,settings,'confirm')
    assert receipt.count('unscheduled commitment')==2
    rows=list(session.scalars(select(Commitment)))
    assert len(rows)==2 and all(row.status=='confirmed' and not row.scheduled_start_utc for row in rows)
    assert handle_confirmation(session,settings,'confirm') is None
    assert session.query(Commitment).count()==2


def test_revoked_policy_invalidates_preview(session,settings):
    from ahsan_os.schemas import Interpretation, ExtractedCommitment
    from ahsan_os.services.telegram_actions import preview_action,handle_confirmation
    from ahsan_os.services.permissions import save_policy
    from ahsan_os.models import Commitment
    preview_action(session,settings,'revoke',Interpretation(event_type='commitment.proposed',
        privacy_class='non_sensitive',safe_summary='',assistant_reply='Preview',commitments=[ExtractedCommitment(title='Synthetic plan',pillar='personal')]))
    save_policy(session,settings,{'commitment_changes':False},1)
    assert 'permissions changed' in handle_confirmation(session,settings,'confirm')
    assert not session.scalars(select(Commitment)).all()


@pytest.mark.asyncio
async def test_compound_facts_do_not_swallow_new_plan(session,settings,monkeypatch):
    from ahsan_os.schemas import Interpretation, ExtractedCommitment
    from ahsan_os.services.ai import AIInterpretationResult
    from ahsan_os.services.telegram import process_telegram_update
    from ahsan_os.models import CoachAction, DailyPulse, Commitment
    _,settings.worker_public_key=generate_keypair()
    calls=[]
    def interpret(self,db,text,**kwargs):
        calls.append(text)
        return AIInterpretationResult(Interpretation(event_type='commitment.proposed',intent='log',
            privacy_class='non_sensitive',safe_summary='',assistant_reply='Preview',commitments=[ExtractedCommitment(title='Collect passport',pillar='personal')]))
    monkeypatch.setattr('ahsan_os.services.ai.AIInterpreter.interpret',interpret)
    raw=json.dumps({'update_id':200,'message':{'date':int(utc_now().timestamp()),'from':{'id':12345},
        'chat':{'id':12345,'type':'private'},'text':'Rest day, mood 3, energy 3, stress 8\nGet the passport today'}}).encode()
    result=await process_telegram_update(session,settings,raw)
    assert result['action_reply'] and len(calls)==1
    assert session.query(DailyPulse).count()==1 and session.query(Commitment).count()==0
    assert session.query(CoachAction).filter_by(action_type='telegram_change').count()==1
    reply=reply_text(session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.target=='telegram')),settings)
    assert 'mood 3/10' in reply and 'Commitment preview' in reply and 'Collect passport' in reply
    await process_telegram_update(session,settings,raw)
    assert len(calls)==1 and session.query(DailyPulse).count()==1


def test_calendar_edit_does_not_reopen_completed_item(session,settings,monkeypatch):
    from test_calendar import CalendarService,google_event
    from ahsan_os.models import Commitment,IntegrationCredential
    from ahsan_os.connectors.google import reconcile_calendar
    session.add(IntegrationCredential(integration='google',ciphertext=b'test'))
    service=CalendarService([{'items':[google_event('first',12)]},{'items':[google_event('second',14)]}])
    monkeypatch.setattr('ahsan_os.connectors.google.ensure_ahsan_calendar',lambda *a:'calendar-1')
    monkeypatch.setattr('ahsan_os.connectors.google.google_credentials',lambda *a:object())
    monkeypatch.setattr('ahsan_os.connectors.google.build',lambda *a,**kw:service)
    reconcile_calendar(session,settings)
    row=session.query(Commitment).one();row.status='completed';session.flush()
    reconcile_calendar(session,settings)
    assert row.status=='completed'


def test_cleanup_is_exact_recoverable_and_does_not_award_xp(session,settings):
    from test_reliable_telegram import item
    from ahsan_os.models import XPLedger
    from ahsan_os.services.commitment_archive import preview_archive,apply_archive,restore_commitment
    from ahsan_os.services.dashboard import commitment_records
    a=item(session,settings,'Synthetic proposal A');b=item(session,settings,'Synthetic proposal B')
    cutoff=utc_now()
    manifest=preview_archive(session,settings,[a.commitment_id],cutoff)
    assert len(commitment_records(session,settings,active_only=True))==2
    with pytest.raises(ValueError,match='Separate owner approval'):
        apply_archive(session,settings,manifest)
    assert apply_archive(session,settings,manifest,confirmed=True)['archived']==1
    assert a.status=='proposed' and b.archived_at is None
    assert [row['id'] for row in commitment_records(session,settings,active_only=True)]==[b.commitment_id]
    assert session.query(XPLedger).count()==0
    restore_commitment(session,settings,a.commitment_id,2,confirmed=True)
    assert a.status=='proposed' and a.archived_at is None and a.revision==3
    assert session.query(XPLedger).count()==0


def test_cleanup_revision_drift_aborts_entire_batch(session,settings):
    from test_reliable_telegram import item
    from ahsan_os.services.commitment_archive import preview_archive,apply_archive
    a=item(session,settings,'Drift A');b=item(session,settings,'Drift B')
    manifest=preview_archive(session,settings,[a.commitment_id,b.commitment_id],utc_now())
    b.revision+=1;session.flush()
    with pytest.raises(ValueError,match='inventory changed'):
        apply_archive(session,settings,manifest,confirmed=True)
    assert not a.archived_at and not b.archived_at


def test_versioned_history_survives_service_and_data_key_rotation(settings):
    from ahsan_os.crypto import generate_symmetric_key
    from ahsan_os.services.conversation_history import encrypt_history,decrypt_history
    old=encrypt_history(b'legacy synthetic',settings)
    old_service=settings.core_service_secret
    first=generate_symmetric_key()
    settings.conversation_encryption_key=first
    settings.conversation_encryption_key_id='key1'
    new=encrypt_history(b'new synthetic',settings)
    assert new.startswith(b'AOS2:key1\x00')
    settings.core_service_secret='rotated-service'
    settings.conversation_legacy_service_secrets=[old_service]
    assert decrypt_history(old,settings)==b'legacy synthetic'
    assert decrypt_history(new,settings)==b'new synthetic'
    settings.conversation_legacy_keys={'key1':first}
    settings.conversation_encryption_key=generate_symmetric_key()
    settings.conversation_encryption_key_id='key2'
    assert decrypt_history(new,settings)==b'new synthetic'
    with pytest.raises(Exception):decrypt_history(new,settings,purpose='assistant_receipt')
    settings.conversation_legacy_keys={}
    with pytest.raises(ValueError,match='key unavailable'):decrypt_history(new,settings)


def test_bare_pulse_reply_is_bound_to_delivered_field_and_original_date(session,settings):
    from ahsan_os.services.pulse_prompts import pulse_from_reply
    prior=(utc_now()-timedelta(days=2)).date()
    job=ProjectionOutbox(user_id=settings.user_id,target='telegram',job_type='adaptive_checkin',status='completed',
        dedupe_key='prompt',payload={'message_ids':[123],'pulse_fields':['energy'],'pulse_date':prior.isoformat()})
    session.add(job);session.flush()
    pulse,question=pulse_from_reply(session,settings,{'reply_to_message':{'message_id':123}},'6','answer',utc_now(),'Asia/Karachi',None)
    assert question is None and pulse.energy==6 and pulse.mood is None
    assert pulse.intended_date==prior and pulse.prompt_id==job.job_id
    record_daily_pulse(session,pulse,settings)
    assert effective_pulse(session,settings.user_id,prior).energy==6
    job.payload={**job.payload,'pulse_fields':['mood','energy','stress']}
    pulse,question=pulse_from_reply(session,settings,{'reply_to_message':{'message_id':123}},'6','ambiguous',utc_now(),'Asia/Karachi',None)
    assert pulse is None and 'separately' in question


def test_read_permission_blocks_seed_history_and_model_calls(session,settings,monkeypatch):
    from ahsan_os.services.conversation_history import store_private_turn,history_messages
    from ahsan_os.services.permissions import save_policy
    from ahsan_os.services.ai import _context_pack
    from ahsan_os.services.coach import assistant_context,smart_coach_reply
    from ahsan_os.schemas import AssistantQuery
    store_private_turn(session,settings,'private','user','SYNTHETIC STORED CONTEXT');session.flush()
    save_policy(session,settings,{'read_records':False},1)
    assert not history_messages(session,settings,private=True)
    assert 'SYNTHETIC' not in _context_pack(session,settings.user_id,settings=settings)
    query=AssistantQuery(message='What did my notes say?')
    context=assistant_context(session,query,settings)
    assert not context['tools_used'] and not context['private_evidence']
    monkeypatch.setattr('ahsan_os.services.coach.OpenAI',lambda **kw:pytest.fail('No provider call permitted'))
    assert 'disabled' in smart_coach_reply(session,query,context,settings)


def test_commitment_batch_conflict_rolls_back_all_actions(session,settings):
    from ahsan_os.services.actions import execute_typed_action,ActionConflict
    from ahsan_os.models import Commitment
    start=utc_now()+timedelta(days=1);end=start+timedelta(hours=1)
    parameters={'items':[{'operation':'commitment_create','parameters':{'title':title,'pillar':'personal',
        'start':start.isoformat(),'end':end.isoformat()}} for title in ('First','Overlapping second')]}
    with pytest.raises(ActionConflict):
        execute_typed_action(session,settings,'commitment_batch',parameters,'conflicting-batch',True)
    assert session.query(Commitment).count()==0
    assert session.query(Event).count()==0
    assert session.query(ProjectionOutbox).count()==0


def submission(identity, **values):
    return DailyPulseIn(source_event_id=identity, occurred_at=utc_now(), source_timezone='Asia/Karachi', **values)


def test_pulse_partial_updates_merge_and_clears_are_explicit(session, settings):
    first, _ = record_daily_pulse(session, submission('a', mood=3, energy=4), settings)
    record_daily_pulse(session, submission('b', stress=8, expected_revision=0), settings)
    state = effective_pulse(session, settings.user_id, first.operational_date)
    assert (state.mood, state.energy, state.stress, state.revision) == (3,4,8,2)
    with pytest.raises(ValueError, match='revision conflict'):
        record_daily_pulse(session, submission('conflict', energy=7, expected_revision=0), settings)
    clear = submission('clear', fields=['mood'], mood=None, expected_revision=2)
    record_daily_pulse(session, clear, settings)
    _, created = record_daily_pulse(session, clear, settings)
    assert not created
    state = effective_pulse(session, settings.user_id, first.operational_date)
    assert (state.mood, state.energy, state.stress, state.revision) == (None,4,8,3)
    assert context_load_for_date(session,settings,first.operational_date)['components']['energy_depletion'] == .6


def test_pulse_intended_date_and_identity_conflict(session, settings):
    actual = (utc_now()-timedelta(days=2)).date()
    data = submission('late', energy=6, intended_date=actual)
    row, _ = record_daily_pulse(session,data,settings)
    assert row.operational_date == actual
    with pytest.raises(ValueError, match='Submission conflict'):
        record_daily_pulse(session,data.model_copy(update={'intended_date':actual-timedelta(days=1)}),settings)


def test_local_only_interpretation_never_calls_provider_or_budget(session,settings,monkeypatch):
    interpreter = AIInterpreter(settings)
    interpreter.client = SimpleNamespace()
    def forbidden(*a,**kw):
        raise AssertionError('Provider, context, and budget must not be touched')
    monkeypatch.setattr('ahsan_os.services.ai.analysis_allowed', forbidden)
    result = interpreter.interpret(session, 'Keep this local: account number synthetic',
        occurred_at=utc_now(), source_timezone='Asia/Karachi')
    assert result.interpretation.privacy_class == 'local_only'


@pytest.mark.parametrize('offline_key', [True,False])
def test_local_only_intake_uses_offline_quarantine_not_cloud(session,settings,offline_key):
    private, public = generate_keypair()
    settings.cloud_vault_enabled = settings.cloud_vault_materialization_enabled = True
    _, settings.cloud_vault_public_key = generate_keypair()
    if offline_key:
        settings.worker_public_key = public
    text='local-only synthetic note'
    raw=json.dumps({'update_id':91,'message':{'from':{'id':12345},
        'chat':{'id':12345,'type':'private'},'text':text}}).encode()
    result=enqueue_update(session,settings,raw)
    assert result['quarantined'] == offline_key
    assert enqueue_update(session,settings,raw)['duplicate']
    assert not session.scalars(select(Event)).all()
    envelopes=list(session.scalars(select(EncryptedEnvelope)))
    assert len(envelopes)==int(offline_key)
    if offline_key:
        assert envelopes[0].recipient_type=='windows'
        assert envelopes[0].status=='quarantined_local_only'
        assert unseal(envelopes[0].ciphertext,private)==raw
    jobs=list(session.scalars(select(ProjectionOutbox)))
    assert len(jobs)==1 and jobs[0].target=='telegram'
    assert text not in reply_text(jobs[0],settings)
