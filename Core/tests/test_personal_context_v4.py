from datetime import timedelta,date
import json
import pytest
from sqlalchemy import select,func
from ahsan_os.models import Event,ProjectionOutbox,CoachAction,XPLedger,utc_now,Profile
from ahsan_os.schemas import EventCreate,Interpretation,ExtractedActivity,ExtractedCommitment,DailyPulseIn
from ahsan_os.crypto import generate_keypair
from ahsan_os.services.event_store import create_event
from ahsan_os.services.personal_context import save_statement,read_statements,statement_reply
from ahsan_os.services.telegram_actions import handle_confirmation,preview_action
from ahsan_os.services.telegram_delivery import reply_text
from ahsan_os.services.turn_accounting import completed_parts,claim
from ahsan_os.services.prayers import record,history,preferences,save_preferences,fetch_timings,snooze,from_text
from ahsan_os.services.notification_preflight import refresh
from ahsan_os.services.checkins import _enqueue
from ahsan_os.services.behavioral import record_daily_pulse


def event(session,settings):
    return create_event(session,EventCreate(source='synthetic',source_event_id='context-origin',event_type='observation.anomaly_candidate',
        occurred_at_utc=utc_now(),operational_timezone='Asia/Karachi',source_timezone='Asia/Karachi',privacy_class='non_sensitive',payload={},confidence=1),settings)[0]


def test_explanations_encrypted_private_and_corrected_only_after_confirmation(session,settings):
    original=event(session,settings);on=utc_now().date()
    row=save_statement(session,settings,'Walked around the book festival',source_id='explanation-1',on=on,references=[original.event_id])
    assert 'book festival' not in json.dumps(row.payload)
    assert 'error' in read_statements(session,settings,on,on)
    assert 'book festival' in read_statements(session,settings,on,on,private_authorized=True)['statements'][0]['text']
    prompt=ProjectionOutbox(user_id=settings.user_id,target='telegram',job_type='adaptive_checkin',status='completed',dedupe_key='context-prompt',
        payload={'anomaly_event_id':original.event_id,'context_event_id':row.event_id,'context_answered':True,'context_date':on.isoformat(),'message_ids':[1]})
    session.add(prompt);session.flush()
    reply=statement_reply(session,settings,{'reply_to_message':{'message_id':1}},'Actually, a long walk to the passport office','correct-1')
    assert 'preview' in reply
    assert session.scalar(select(func.count()).select_from(Event).where(Event.event_type=='context.statement'))==1
    receipt=handle_confirmation(session,settings,'confirm')
    assert 'corrected' in receipt
    result=read_statements(session,settings,on,on,private_authorized=True)
    assert len(result['statements'])==1 and 'passport office' in result['statements'][0]['text']
    assert session.get(Event,row.event_id)


def test_unknown_prayer_has_no_xp_and_alias_correction_is_versioned(session,settings):
    on=history(session,settings,1)[0]['date']
    assert all(x['state']=='unknown' for x in history(session,settings,1)[0]['prayers'].values())
    first=record(session,settings,name='zohr',state='completed',on=on,source_id='a',expected_revision=0)
    assert not record(session,settings,name='dhuhr',state='completed',on=on,source_id='a')['created']
    with pytest.raises(ValueError):record(session,settings,name='dhuhr',state='not_completed',on=on,source_id='a')
    with pytest.raises(ValueError):record(session,settings,name='dhuhr',state='unknown',on=on,source_id='b',expected_revision=0)
    record(session,settings,name='dhuhr',state='unknown',on=on,source_id='b',expected_revision=first['revision'])
    assert history(session,settings,1)[0]['prayers']['dhuhr']['state']=='unknown'
    assert not session.scalar(select(func.count()).select_from(XPLedger))


def test_prayer_lookup_disabled_and_fail_closed_for_wrong_date(session,settings):
    import httpx
    assert fetch_timings(session,settings,utc_now().date())['status']=='disabled'
    with pytest.raises(ValueError):save_preferences(session,settings,{'reminders':['fajr']},1)
    save_preferences(session,settings,{'city':'Synthetic city','country':'Pakistan','method':1,'school':0,'reminders':['dhuhr']},1)
    def respond(request):return httpx.Response(200,json={'data':{'meta':{'timezone':'Asia/Karachi'},'date':{'gregorian':{'date':'01-01-1900'}},'timings':{}}})
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        assert fetch_timings(session,settings,utc_now().date(),client=client)['status']=='unavailable'


def test_snooze_deduplicates_and_does_not_record_completion(session,settings):
    save_preferences(session,settings,{'city':'Synthetic city','country':'Pakistan','method':1,'school':0,'reminders':['dhuhr']},1)
    first=snooze(session,settings,'dhuhr',15,'snooze-1')
    assert snooze(session,settings,'dhuhr',15,'snooze-1')['job_id']==first['job_id']
    with pytest.raises(ValueError):snooze(session,settings,'dhuhr',30,'snooze-1')
    assert all(x['state']=='unknown' for x in history(session,settings,1)[0]['prayers'].values())


def test_eight_action_limit_keeps_encrypted_overflow(session,settings):
    for i in range(8):assert claim(session,settings,'turn','part-'+str(i),draft='private prose')
    assert not claim(session,settings,'turn','part-9',draft='private overflow prose')
    row=session.scalar(select(CoachAction).where(CoachAction.action_type=='telegram_turn_accounting'))
    assert len(row.proposal['actions'])==8 and len(row.proposal['overflow'])==1
    assert 'private overflow prose' not in json.dumps(row.proposal)


def test_completed_activity_and_new_plan_are_independent_idempotent_parts(session,settings):
    _,settings.worker_public_key=generate_keypair()
    turn=Interpretation(event_type='activity.logged',privacy_class='non_sensitive',intent='action',
        completed_activities=[ExtractedActivity(source_span='I finished walking',pillar='health')],
        commitments=[ExtractedCommitment(title='Get passport',pillar='personal')])
    text='I finished walking; I will get my passport'
    assert completed_parts(session,settings,'mixed',text,turn)
    assert completed_parts(session,settings,'mixed',text,turn)
    action,preview=preview_action(session,settings,'mixed',turn)
    assert 'Unscheduled' in preview and action.status=='proposed'
    assert session.scalar(select(func.count()).select_from(XPLedger))==1


def test_quoted_and_future_activities_never_award_xp(session,settings):
    turn=Interpretation(event_type='activity.logged',privacy_class='non_sensitive',completed_activities=[ExtractedActivity(source_span='I finished walking')])
    assert completed_parts(session,settings,'quoted','"I finished walking"',turn)==[]
    assert not session.scalar(select(func.count()).select_from(XPLedger))


def test_queued_ratings_refresh_after_dashboard_submission(session,settings):
    now=utc_now();on=now.astimezone(__import__('zoneinfo').ZoneInfo('Asia/Karachi')).date()
    _enqueue(session,settings,'stale-question','Evening check-in. If useful, reply with mood, energy, stress from 0–10.',
        checkin_kind='evening',pulse_fields=['mood','energy','stress'],pulse_date=on.isoformat())
    record_daily_pulse(session,DailyPulseIn(source_event_id='answered',occurred_at=now,source_timezone='Asia/Karachi',intended_date=on,mood=5,energy=6),settings)
    job=session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.dedupe_key=='stale-question'))
    assert refresh(session,settings,job,now) is None
    assert job.payload['pulse_fields']==['stress']
    assert 'mood, energy' not in reply_text(job,settings)


def test_anomaly_shadow_requires_comparable_baseline_and_does_not_send(session,settings):
    from test_dashboard_repairs import measurement
    from ahsan_os.services.personal_context import evaluate
    now=utc_now()
    for days in range(1,16):measurement(session,settings,'steps',10000 if days==1 else 1000,'steps',at=now-timedelta(days=days))
    assert evaluate(session,settings,now)==0
    candidates=list(session.scalars(select(Event).where(Event.event_type=='observation.anomaly_candidate')))
    assert len(candidates)==1 and candidates[0].payload['baseline_days']==14
    assert not session.scalar(select(func.count()).select_from(ProjectionOutbox).where(ProjectionOutbox.target=='telegram'))
    assert evaluate(session,settings,now)==0
    assert session.scalar(select(func.count()).select_from(Event).where(Event.event_type=='observation.anomaly_candidate'))==1


def test_narrative_comparison_freezes_zero_and_partial_periods(session,settings):
    from ahsan_os.models import ReportPeriod,ReportRevision
    from ahsan_os.services.report_comparison import freeze_comparison
    from ahsan_os.services.report_narrative import _review
    key='steps|self_report|steps'
    prior=ReportPeriod(user_id=settings.user_id,period_type='weekly',period_start=date(2026,10,4),period_end=date(2026,10,10),
        operational_timezone='Asia/Karachi',cutoff_hour=0,published_at=utc_now())
    current=ReportPeriod(user_id=settings.user_id,period_type='weekly',period_start=date(2026,10,11),period_end=date(2026,10,17),
        operational_timezone='Asia/Karachi',cutoff_hour=0)
    session.add_all([prior,current]);session.flush()
    previous={'metrics':{key:{'sources':['self_report'],'total':0,'average':0,'coverage_days':7}}}
    session.add(ReportRevision(report_id=prior.report_id,revision_number=1,revision_type='quantitative',content=previous,
        input_hash='a'*64,model_version='synthetic',scoring_version='v1',local_context_status='missing',change_summary='synthetic'))
    session.flush()
    metrics={key:{'sources':['self_report'],'total':10,'average':2,'coverage_days':5}}
    frozen=freeze_comparison(session,current,{'metrics':metrics})
    assert frozen['rows'][0]['change']==10 and frozen['rows'][0]['percent_change'] is None
    assert frozen['rows'][0]['current_per_observed_day']==2
    previous['metrics'][key]['total']=999
    assert frozen['rows'][0]['previous']==0
    current.policy_meta={'partial':True}
    assert freeze_comparison(session,current,{'metrics':metrics})['reason']=='partial_transition_period'
    review=_review(json.dumps({'metrics':metrics,'comparison':frozen}),'synthetic')
    assert 350<=review['word_count']<=500


def test_old_restore_reconciles_later_archive_before_reminders(session,settings):
    from test_reliable_telegram import item
    from ahsan_os.services.commitment_archive import preview_archive,apply_archive
    from ahsan_os.services.restore_safety import lifecycle_manifest,preview_overlay,apply_overlay
    row=item(session,settings);archive=preview_archive(session,settings,[row.commitment_id],utc_now())
    apply_archive(session,settings,archive,confirmed=True)
    ledger=lifecycle_manifest(session,settings)
    # Emulate this one row arriving from an older synthetic backup.
    row.archived_at=None;row.revision=1;session.flush()
    preview=preview_overlay(session,settings,ledger)
    with pytest.raises(ValueError):apply_overlay(session,settings,ledger,preview)
    result=apply_overlay(session,settings,ledger,preview,confirmed=True)
    assert result['reconciled']==1 and row.archived_at and row.status=='proposed'
    assert preview_overlay(session,settings,ledger)['changes']==[]


@pytest.mark.asyncio
async def test_missing_provider_message_receipt_is_uncertain_not_delivered(settings,monkeypatch):
    from ahsan_os.services.telegram import send_message,TelegramDeliveryUnknown
    async def provider(*args,**kwargs):return {}
    monkeypatch.setattr('ahsan_os.services.telegram.telegram_api',provider)
    with pytest.raises(TelegramDeliveryUnknown):await send_message(settings,12345,'Synthetic response')


@pytest.mark.asyncio
async def test_interpretation_is_durable_before_action_crash(session,settings,monkeypatch):
    from ahsan_os.services.turns import interpret_once
    from ahsan_os.services.ai import AIInterpretationResult
    calls=[]
    def interpret(*args,**kwargs):
        calls.append(1)
        return AIInterpretationResult(Interpretation(event_type='casual.message',intent='chat',privacy_class='non_sensitive'))
    monkeypatch.setattr('ahsan_os.services.turns.AIInterpreter.interpret',interpret)
    now=utc_now()
    await interpret_once(session,settings,'durable-plan','Synthetic greeting',occurred_at=now,source_timezone='Asia/Karachi')
    session.rollback()  # Simulated downstream crash must not regenerate model intent.
    await interpret_once(session,settings,'durable-plan','Synthetic greeting',occurred_at=now,source_timezone='Asia/Karachi')
    assert len(calls)==1
    with pytest.raises(ValueError):await interpret_once(session,settings,'durable-plan','Changed request',occurred_at=now,source_timezone='Asia/Karachi')


def test_natural_confirmation_follows_exact_delivered_preview_not_generic_okay(session,settings):
    from ahsan_os.services.conversation_history import store_private_turn
    from ahsan_os.services.telegram_delivery import queue_private_reply
    turn=Interpretation(event_type='plan.commitment',intent='action',privacy_class='non_sensitive',
        commitments=[ExtractedCommitment(title='Synthetic errand',pillar='personal')])
    action,text=preview_action(session,settings,'natural-preview',turn)
    store_private_turn(session,settings,'natural-preview','assistant',text)
    delivery=queue_private_reply(session,settings,'natural-preview',text)
    delivery.status='completed';delivery.completed_at=utc_now();delivery.payload={**delivery.payload,'message_ids':[90]}
    action.proposal={**action.proposal,'preview_delivery_job_id':delivery.job_id};session.flush()
    assert handle_confirmation(session,settings,'okay') is None
    assert 'confirmed, unscheduled' in handle_confirmation(session,settings,'yes, do it')


@pytest.mark.asyncio
async def test_rest_ratings_and_new_plan_all_accounted_for(session,settings,monkeypatch):
    from test_reliable_telegram import update
    from ahsan_os.services.telegram import process_telegram_update
    from ahsan_os.services.ai import AIInterpretationResult
    _,settings.worker_public_key=generate_keypair()
    def interpret(*args,**kwargs):return AIInterpretationResult(Interpretation(event_type='plan.commitment',intent='action',
        privacy_class='non_sensitive',commitments=[ExtractedCommitment(title='Visit book festival',pillar='personal')]))
    monkeypatch.setattr('ahsan_os.services.turns.AIInterpreter.interpret',interpret)
    await process_telegram_update(session,settings,update(30001,'Rest day; energy 6; I will visit the book festival'))
    job=session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.target=='telegram'))
    text=reply_text(job,settings)
    assert 'Rest day noted' in text and 'energy 6/10' in text and 'Visit book festival' in text and 'preview' in text


def test_telegram_prayer_correction_requires_exact_confirmation(session,settings):
    on=history(session,settings,1)[0]['date']
    record(session,settings,name='dhuhr',state='completed',on=on,source_id='first')
    receipts=from_text(session,settings,'Dhuhr not completed today','prayer-correction','Asia/Karachi')
    assert any('correction preview' in x for x in receipts)
    assert history(session,settings,1)[0]['prayers']['dhuhr']['state']=='completed'
    assert 'not completed' in handle_confirmation(session,settings,'confirm')
    assert history(session,settings,1)[0]['prayers']['dhuhr']['state']=='not_completed'
