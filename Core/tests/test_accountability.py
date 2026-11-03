"""Real services/gateway and synthetic records. External providers are denied."""
from datetime import datetime,date,timedelta,timezone
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import uuid
import pytest
from sqlalchemy import select,func
from sqlalchemy.orm import Session
from ahsan_os.models import JobRun,Event,XPLedger,ProjectionOutbox,Profile
from ahsan_os.services import accountability as a,chatgpt_gateway as g
from ahsan_os.services.telegram_delivery import reply_text
from test_conversational_notes import cloud
from test_postgres_repair import pg_engine
DAY=date(2026,10,20)
def at(clock,on=DAY):return datetime.fromisoformat(str(on)+'T'+clock+':00+05:00')
@pytest.fixture
def cfg(cloud,monkeypatch):
    cloud.accountability_notifications_enabled=True;cloud.accountability_effective_at=at('00:00')
    monkeypatch.setattr(a,'utc_now',lambda:at('18:00'));return cloud
def jobs(db):return list(db.scalars(select(ProjectionOutbox).where(ProjectionOutbox.job_type=='accountability_notice').order_by(ProjectionOutbox.created_at)))
def roots(db,kind):return list(db.scalars(select(JobRun).where(JobRun.job_name=='accountability_workflow',JobRun.detail['kind'].as_string()==kind)))
def deliver(db,s,job,now,identity=1):
    job.attempts+=1;state=a.preflight(db,s,job,now)
    if state=='send':job.payload={**job.payload,'message_ids':[identity]};a.delivered(db,s,job,'sent',now);job.status='completed'
    db.commit();return state
def change(db,s,op,p,key=None):
    v=g.prepare(db,s,{'request_id':key or uuid.uuid4().hex,'items':[{'operation':op,'parameters':p}]});db.commit()
    r=g.confirm(db,s,v['action_id'],v['fingerprint']);db.commit();return r['result']['results'][0]

def test_initial_completion_suppresses_four_followups(session,cfg):
    assert a.schedule(session,cfg,at('06:00'))==1
    j=jobs(session)[0];assert deliver(session,cfg,j,at('06:00'))=='send'
    assert roots(session,'morning')[0].status=='awaiting_response'
    result=change(session,cfg,'checkin_submit',{'kind':'morning','on':str(DAY),'response':'Synthetic priority; no ratings supplied.'})
    assert result['completion']=='completed'
    for clock in ['07:00','09:00','12:00','15:00']:assert a.schedule(session,cfg,at(clock))==0
    assert len(jobs(session))==1 and roots(session,'morning')[0].status=='completed'
    assert not a.private_rows(session,cfg,'journal_record') and session.scalar(select(func.count()).select_from(XPLedger))==0

def test_morning_health_uses_measurement_freshness_sources_and_owner(session,cfg):
    from decimal import Decimal
    from ahsan_os.models import Metric
    def metric(name,value,end,source='synthetic',owner=None,on=DAY):
        end=end.astimezone(timezone.utc)
        event=Event(user_id=owner or cfg.user_id,source='synthetic-health',source_event_id=uuid.uuid4().hex,
            event_type='metric',occurred_at_utc=end,source_timezone='Asia/Karachi',operational_timezone='Asia/Karachi',
            operational_date=on,privacy_class='non_sensitive',payload={})
        session.add(event);session.flush()
        session.add(Metric(event_id=event.event_id,metric_name=name,value_number=Decimal(value),unit='hours',
            source=source,time_start_utc=end-timedelta(hours=1),time_end_utc=end,operational_date=on,payload_hash=uuid.uuid4().hex))
    now=at('06:00')
    metric('sleep_duration','7.5',at('05:30'))
    metric('sleep_duration','6',at('04:30'))
    metric('sleep_duration','8',at('05:00'),'other-source')
    metric('time_in_bed','9',at('05:30'))
    metric('sleep_duration','99',at('07:00'))  # future, not usable yet
    metric('sleep_duration','98',now-timedelta(hours=25),'stale')
    metric('sleep_duration','97',at('05:30'),'foreign',owner='another-owner')
    metric('steps','96',now-timedelta(hours=2),'previous-day',on=DAY-timedelta(days=1))
    session.flush()
    ctx=a.context(session,cfg,'morning',DAY,now)
    assert len(ctx['health'])==3
    assert {x['source'] for x in ctx['health']}=={'synthetic','other-source'}
    r=a.root(session,cfg,'morning',DAY,'checkin',at('18:00'),0)
    text=a.prompt(session,cfg,r,now)
    assert 'Recorded sleep duration: 7.5 hours' in text and 'measurement ended 0.5h ago' in text
    assert {m['value'] for m in ctx['health']}=={Decimal('7.5'),Decimal('8'),Decimal('9')}
    assert all('time_end' in m and 'age_hours' in m for m in ctx['health'])

def test_morning_time_in_bed_label_and_missing_health(session,cfg):
    from decimal import Decimal
    from ahsan_os.models import Metric
    now=at('06:00');r=a.root(session,cfg,'morning',DAY,'checkin',at('18:00'),0)
    assert 'Recorded sleep duration' not in a.prompt(session,cfg,r,now)
    event=Event(user_id=cfg.user_id,source='synthetic-health',source_event_id='bed-only',event_type='metric',
        occurred_at_utc=at('05:30'),source_timezone='Asia/Karachi',operational_timezone='Asia/Karachi',
        operational_date=DAY,privacy_class='non_sensitive',payload={})
    session.add(event);session.flush()
    session.add(Metric(event_id=event.event_id,metric_name='time_in_bed',value_number=Decimal('8.25'),unit='hours',
        source='synthetic',time_start_utc=at('00:00').astimezone(timezone.utc),time_end_utc=at('05:30').astimezone(timezone.utc),operational_date=DAY,payload_hash='bed-only'))
    session.flush()
    text=a.prompt(session,cfg,r,now)
    assert 'Time in Bed (not measured sleep): 8.25 hours' in text and 'Recorded sleep duration' not in text
    assert not a.context(session,cfg,'morning',DAY,now+timedelta(hours=25))['health']

def test_unanswered_five_distinct_slots_restart_and_expiry(session,cfg):
    for i,clock in enumerate(['06:00','07:00','09:00','12:00','15:00']):
        assert a.schedule(session,cfg,at(clock))==1
        assert deliver(session,cfg,jobs(session)[-1],at(clock),i+1)=='send'
        assert a.schedule(session,cfg,at(clock))==0
    assert len(jobs(session))==5 and a.schedule(session,cfg,at('18:01'))==0
    assert roots(session,'morning')[0].status=='expired'

def test_quiet_hours_and_prior_evening_date(session,cfg):
    for clock in ['20:30','21:00']:
        a.schedule(session,cfg,at(clock))
        for j in jobs(session):
            if j.status=='pending':deliver(session,cfg,j,at(clock))
    assert a.schedule(session,cfg,at('22:00'))==0
    nextday=DAY+timedelta(days=1);a.schedule(session,cfg,at('08:00',nextday))
    j=next(j for j in reversed(jobs(session)) if j.status=='pending')
    assert deliver(session,cfg,j,at('08:00',nextday))=='send'
    assert str(DAY) in reply_text(j,cfg) and 'Evening check-in' in reply_text(j,cfg)

def test_evening_and_journal_are_independent(session,cfg):
    a.schedule(session,cfg,at('19:30'))
    change(session,cfg,'checkin_submit',{'kind':'evening','on':str(DAY),'response':'Synthetic rest and reflection.','rest_day':True})
    j=jobs(session)[0];assert deliver(session,cfg,j,at('19:30'))=='send'
    journal=change(session,cfg,'journal_save',{'on':str(DAY),'text':'Synthetic exact journal original.'})
    assert journal['state']=='saved_online'
    a.resolve_workflows(session,cfg,at('20:00'));assert roots(session,'journal')[0].status=='completed'
    a.schedule(session,cfg,at('20:00'));assert len(jobs(session))==1

def test_journal_cross_channel_exact_duplicate(session,cfg):
    p={'on':str(DAY),'text':'Synthetic journal, exactly once.'}
    first=change(session,cfg,'journal_save',p);second=change(session,cfg,'journal_save',p)
    assert first['journal_id']==second['journal_id'] and second['duplicate'] and len(a.private_rows(session,cfg,'journal_record'))==1

def test_completion_before_retry_cancels_without_event(session,cfg):
    a.schedule(session,cfg,at('06:00'));j=jobs(session)[0]
    assert a.preflight(session,cfg,j,at('06:00'))=='send';session.commit()
    change(session,cfg,'checkin_submit',{'kind':'morning','on':str(DAY),'response':'Synthetic short answer.'})
    assert a.preflight(session,cfg,j,at('06:02'))=='suppress' and session.scalar(select(func.count()).select_from(Event))==0

def test_late_worker_skips_expired_slots_and_pause(session,cfg):
    a.schedule(session,cfg,at('14:30'));assert jobs(session)==[]
    assert len(list(session.scalars(select(JobRun).where(JobRun.job_name=='accountability_slot',JobRun.status=='expired'))))>=4
    p=session.get(Profile,cfg.user_id);p.checkins_paused_until=at('16:00');session.commit()
    a.schedule(session,cfg,at('15:00'));assert jobs(session)==[]

def test_screen_time_identical_or_conflicting_and_windows_separate(session,cfg):
    nextday=DAY+timedelta(days=1);a.schedule(session,cfg,at('10:00',nextday))
    p={'on':str(DAY),'total_minutes':100,'provenance':'self_reported','source_reference':'Synthetic owner statement'}
    first=change(session,cfg,'screen_time',p);again=change(session,cfg,'screen_time',{**p,'source_reference':'Synthetic second channel'})
    assert first['record_id']==again['record_id'] and again['state']=='existing_receipt'
    with pytest.raises(ValueError):change(session,cfg,'screen_time',{**p,'total_minutes':101})
    session.rollback();a.resolve_workflows(session,cfg,at('10:01',nextday))
    assert next(r for r in roots(session,'screen_time') if r.detail['on']==str(DAY)).status=='completed'
    from ahsan_os.services.digital_activity import read
    result=read(session,cfg,{'date_from':str(DAY),'date_to':str(DAY)})
    assert len(result['iphone']['records'])==1 and result['daily']==[] and 'combined_total' not in result

def test_finance_private_resolved_no_empty_digest(session,cfg):
    assert not a.nonempty_finance(session,cfg,DAY)
    q=change(session,cfg,'finance_question',{'on':str(DAY),'kind':'unrecorded','explanation':'Synthetic purchase needs clarification.','source_reference':'Explicit synthetic owner request','amount_minor':12345})
    assert a.nonempty_finance(session,cfg,DAY)
    a.schedule(session,cfg,at('18:00'));j=jobs(session)[0];assert '12345' not in reply_text(j,cfg)
    change(session,cfg,'finance_question',{'question_id':q['record_id'],'expected_revision':1,'on':str(DAY),'kind':'unrecorded','state':'dismissed','explanation':'Owner says this was not a purchase.','source_reference':'Explicit synthetic correction'})
    assert deliver(session,cfg,j,at('18:00'))=='suppress' and session.scalar(select(func.count()).select_from(XPLedger))==0

def test_callback_owner_message_binding_and_duplicate(session,cfg):
    a.schedule(session,cfg,at('06:00'));j=jobs(session)[0];deliver(session,cfg,j,at('06:00'),identity=25)
    slot=session.get(JobRun,j.payload['active_accountability_slots'][0]);token=slot.detail['callback_token']
    update={'update_id':20,'callback_query':{'id':'synthetic-query','from':{'id':cfg.telegram_allowed_user_id},'data':'an:d:'+token,'message':{'message_id':25,'chat':{'id':cfg.telegram_allowed_user_id,'type':'private'}}}}
    from unittest.mock import patch
    with patch.object(a,'utc_now',return_value=at('06:10')):
        result=a.callback(session,cfg,update);session.commit();assert result['state']=='dismissed' and a.callback(session,cfg,update)==result
        bad={**update,'update_id':21,'callback_query':{**update['callback_query'],'from':{'id':999}}}
        with pytest.raises(ValueError):a.callback(session,cfg,bad)
    assert len(a.private_rows(session,cfg,'notification_callback'))==1

def test_discord_callback_requires_exact_physical_destination(session,cfg):
    from unittest.mock import patch
    cfg.notification_channel='discord';cfg.discord_dm_channel_id='234567890123456789'
    a.schedule(session,cfg,at('06:00'));j=jobs(session)[0]
    deliver(session,cfg,j,at('06:00'),identity=25)
    slot=session.get(JobRun,j.payload['active_accountability_slots'][0])
    update={'transport':'discord','update_id':30,'callback_query':{'id':'synthetic-discord-control',
        'from':{'id':cfg.telegram_allowed_user_id},'data':'an:s:'+slot.detail['callback_token'],
        'message':{'message_id':25,'chat':{'id':cfg.telegram_allowed_user_id,'type':'private'}}}}
    with patch.object(a,'utc_now',return_value=at('06:10')):
        with pytest.raises(ValueError,match='delivery binding'):a.callback(session,cfg,update)
        j.payload={**j.payload,'delivery_channel':'discord','discord_dm_channel_id':cfg.discord_dm_channel_id}
        session.flush()
        result=a.callback(session,cfg,update);session.commit()
        assert result['state']=='snoozed' and a.callback(session,cfg,update)==result
    assert len(a.private_rows(session,cfg,'notification_callback'))==1


def test_policy_revision_and_bulk_atomicity(session,cfg):
    one={'operation':'checkin_submit','parameters':{'kind':'morning','on':str(DAY),'response':'Synthetic answer.'}}
    p=g.prepare(session,cfg,{'request_id':'synthetic-atomic-checkins','items':[one,{**one,'parameters':{**one['parameters'],'response':'Synthetic competing update.'}}]});session.commit()
    with pytest.raises(ValueError):g.confirm(session,cfg,p['action_id'],p['fingerprint'])
    session.rollback();assert a.checkin(session,cfg,'morning',DAY) is None
    pp=g.prepare(session,cfg,{'request_id':'synthetic-policy-preview','items':[{'operation':'notification_policy','parameters':{'expected_revision':0,'preferences':{}}}]});session.commit()
    change(session,cfg,'notification_policy',{'expected_revision':0,'preferences':{'daily_limit':5}})
    with pytest.raises(ValueError):g.confirm(session,cfg,pp['action_id'],pp['fingerprint'])

def test_aggregate_daily_cap_and_not_transport_completion(session,cfg):
    a.schedule(session,cfg,at('20:45'));j=jobs(session)[0];assert len(j.payload['accountability_slots'])<=3
    assert deliver(session,cfg,j,at('20:45'))=='send'
    for r in roots(session,'evening')+roots(session,'journal'):assert r.status!='completed'
    budget=session.scalar(select(JobRun).where(JobRun.job_name=='accountability_budget'));budget.detail={**budget.detail,'jobs':[str(i) for i in range(15)]};session.commit()
    a.schedule(session,cfg,at('21:00'));j=next(x for x in jobs(session) if x.status=='pending');assert deliver(session,cfg,j,at('21:00'))=='suppress'

def test_probable_finance_duplicate_needs_revised_review(session,cfg):
    from test_finance import acct,tx
    account=acct(session,cfg);old=tx(session,cfg,account,300,'expense')
    raw={'account_id':account,'on':'2026-10-19','kind':'expense','amount_minor':300}
    p=g.prepare(session,cfg,{'request_id':'synthetic-possible-duplicate','items':[{'operation':'finance_transaction','parameters':raw}]});session.commit()
    assert old['record_id'] in p['preview'][0]['parameters']['duplicate_candidates']
    with pytest.raises(ValueError):g.confirm(session,cfg,p['action_id'],p['fingerprint'])
    session.rollback();raw['distinct_duplicate_ids']=[old['record_id']]
    result=change(session,cfg,'finance_transaction',raw);assert result['canonical']['record_id']!=old['record_id']

def test_disabled_flag_no_new_scheduler(session,cfg):
    cfg.accountability_notifications_enabled=False
    assert a.schedule(session,cfg,at('06:00'))==0 and jobs(session)==[] and a.read(session,cfg,'notification_status',{})['enabled'] is False
    from ahsan_os.services.checkins import schedule_due_checkins
    assert schedule_due_checkins(session,cfg,at('06:00'))==0

@pytest.mark.parametrize('kind',['morning','report'])
def test_old_notices_never_replay_after_cutover(session,cfg,monkeypatch,kind):
    from ahsan_os import worker
    from ahsan_os.services.event_store import queue_projection
    cfg.accountability_notifications_enabled=False
    monkeypatch.setattr(worker,'get_settings',lambda:cfg)
    monkeypatch.setattr(worker,'SessionLocal',lambda:Session(session.bind,expire_on_commit=False))
    monkeypatch.setattr(worker,'utc_now',lambda:at('06:01'))
    def forbidden(*args,**kwargs):pytest.fail('Old notification replay forbidden')
    monkeypatch.setattr(worker,'send_message',forbidden)
    j=queue_projection(session,event_id=None,user_id=cfg.user_id,target='telegram',job_type='weekly_report_ready' if kind=='report' else 'adaptive_checkin',payload={'chat_id':cfg.telegram_allowed_user_id,'text':'Synthetic obsolete prompt',**({'checkin_kind':'morning','pulse_date':str(DAY-timedelta(days=1))} if kind=='morning' else {})},dedupe_key='synthetic-old-notice-'+kind)
    j.available_at=at('06:00');session.commit()
    assert worker.process_one_job();session.expire_all();session.refresh(j);assert j.status=='cancelled'

def test_report_requires_publication_and_never_replays_enrichment(session,cfg):
    from ahsan_os.models import ReportPeriod,ReportRevision
    r=ReportPeriod(user_id=cfg.user_id,period_type='weekly',period_start=DAY-timedelta(days=7),period_end=DAY-timedelta(days=1),operational_timezone='Asia/Karachi',state='collecting')
    session.add(r);session.flush();a.schedule(session,cfg,at('14:30'));assert jobs(session)==[]
    r.state='published_quantitative';r.published_at=at('14:30')
    revision=ReportRevision(report_id=r.report_id,revision_number=1,revision_type='quantitative',input_hash='a'*64,change_summary='Synthetic',local_context_status='missing',model_version='none',scoring_version='synthetic',published_at=at('16:00'))
    session.add(revision);session.flush();assert a.schedule(session,cfg,at('14:30'))==1
    j=jobs(session)[0];assert deliver(session,cfg,j,at('14:30'))=='send' and 'Published revision 1' in reply_text(j,cfg)
    r.state='published_enriched';session.add(ReportRevision(report_id=r.report_id,revision_number=2,revision_type='enriched',input_hash='b'*64,change_summary='Synthetic',local_context_status='complete',model_version='none',scoring_version='synthetic'))
    session.flush();assert a.schedule(session,cfg,at('14:31'))==0 and len(jobs(session))==1

def test_partial_snooze_expiry_rest_and_sleep(session,cfg,monkeypatch):
    monkeypatch.setattr(a,'utc_now',lambda:at('06:05'))
    a.schedule(session,cfg,at('06:00'));j=jobs(session)[0];deliver(session,cfg,j,at('06:00'))
    r=roots(session,'morning')[0]
    change(session,cfg,'checkin_submit',{'kind':'morning','on':str(DAY),'response':'Draft only','state':'partial'})
    assert not a.complete(session,cfg,r)
    a.control(session,cfg,{'workflow_id':r.run_id,'expected_revision':r.detail['revision'],'action':'snooze','minutes':60},at('06:10'))
    assert a.schedule(session,cfg,at('07:00'))==0
    assert a.schedule(session,cfg,at('07:10'))==1
    r2=roots(session,'journal')[0]
    result=a.control(session,cfg,{'workflow_id':r2.run_id,'expected_revision':r2.detail['revision'],'action':'snooze','minutes':60},at('16:00',DAY+timedelta(days=1)))
    assert result['state']=='expired' and not result['user_completion']
    profile=session.get(Profile,cfg.user_id);profile.profile_data={**profile.profile_data,'rest_day_operational_date':str(DAY)}
    assert a.suppression(session,cfg,at('09:00'),r)=='rest_day'
    profile.profile_data={**profile.profile_data,'rest_day_operational_date':None,'sleep_until':at('12:00').isoformat()}
    assert a.suppression(session,cfg,at('09:00'),r)=='sleeping'

def test_desktop_cutover_does_not_alert_for_old_catchup_report(session,cfg):
    from ahsan_os.models import ReportPeriod,ReportRevision
    cfg.worker_jobs_not_before=at('12:00')
    report=ReportPeriod(user_id=cfg.user_id,period_type='weekly',period_start=DAY-timedelta(days=14),
        period_end=DAY-timedelta(days=8),operational_timezone='Asia/Karachi',
        state='published_quantitative',published_at=at('14:30'),
        policy_meta={'publication_at':at('08:00',DAY-timedelta(days=7)).isoformat()})
    session.add(report);session.flush()
    session.add(ReportRevision(report_id=report.report_id,revision_number=1,revision_type='quantitative',
        input_hash='c'*64,change_summary='Synthetic recovery',local_context_status='missing',
        model_version='none',scoring_version='synthetic',published_at=at('14:30')))
    session.flush()
    assert a.schedule(session,cfg,at('14:30'))==0
    assert jobs(session)==[]

def test_short_reply_is_checkin_but_journal_reply_is_not(session,cfg,monkeypatch):
    from ahsan_os.services import telegram_checkins as tc
    monkeypatch.setattr(tc,'utc_now',lambda:at('06:01'))
    a.schedule(session,cfg,at('06:00'));j=jobs(session)[0];deliver(session,cfg,j,at('06:00'),22)
    assert tc.is_checkin('CA study is my focus.',session,cfg,{'reply_to_message':{'message_id':22}})
    assert tc.is_checkin('Morning check-in: resting today.',session,cfg,{})
    assert not tc.is_checkin('Thanks',session,cfg,{})

def test_unknown_transport_restart_is_not_retried(session,cfg,monkeypatch):
    from ahsan_os import worker
    a.schedule(session,cfg,at('06:00'));j=jobs(session)[0];j.attempts=1
    a.preflight(session,cfg,j,at('06:00'));session.commit()
    j.status='processing';j.locked_at=at('06:00');session.commit()
    monkeypatch.setattr(worker,'utc_now',lambda:at('06:20'))
    assert worker.requeue_stale_jobs(session,user_id=cfg.user_id)==1
    assert j.status=='blocked' and j.last_error=='delivery_unknown'
    assert a.preflight(session,cfg,j,at('06:20'))=='suppress'

def test_low_funds_episode_and_unknown_balance(session,cfg):
    from test_finance import acct
    account=acct(session,cfg)
    change(session,cfg,'notification_policy',{'expected_revision':0,'preferences':{'low_funds_minor':{'PKR':200000}}})
    assert a.finance_context(session,cfg,DAY)['low_funds_pending_alert']==['PKR']
    a.schedule(session,cfg,at('18:00'));j=jobs(session)[0];assert deliver(session,cfg,j,at('18:00'))=='send'
    assert a.finance_context(session,cfg,DAY)['low_funds_pending_alert']==[]
    assert not a.nonempty_finance(session,cfg,DAY)

@pytest.mark.parametrize('uncertain',[False,True])
def test_real_worker_path_with_scripted_transport(session,cfg,monkeypatch,uncertain):
    from ahsan_os import worker
    from ahsan_os.services.telegram import TelegramDeliveryUnknown
    cfg.worker_execution_mode='normal'
    monkeypatch.setattr(worker,'get_settings',lambda:cfg)
    monkeypatch.setattr(worker,'SessionLocal',lambda:Session(session.bind,expire_on_commit=False))
    monkeypatch.setattr(worker,'utc_now',lambda:at('06:01'))
    monkeypatch.setattr(a,'utc_now',lambda:at('06:01'))
    a.schedule(session,cfg,at('06:00'));j=jobs(session)[0];j.available_at=at('06:00');session.commit()
    calls=[]
    async def send(settings,chat,text,markup):
        calls.append(markup)
        if uncertain:raise TelegramDeliveryUnknown([])
        return [42]
    monkeypatch.setattr(worker,'send_message',send)
    assert worker.process_one_job()
    session.expire_all();session.refresh(j)
    assert len(calls)==1 and calls[0]['inline_keyboard'][-1][0]['url']=='https://chatgpt.com/'
    assert j.status==('blocked' if uncertain else 'completed')
    r=roots(session,'morning')[0];assert r.status!='completed'
    slot=session.get(JobRun,j.payload['active_accountability_slots'][0])
    assert slot.status==('delivery_unknown' if uncertain else 'sent')
    if uncertain:assert not worker.process_one_job()

def test_http_auth_new_reads_and_receipt_readback(session,cfg):
    from fastapi.testclient import TestClient
    from ahsan_os.api import app,get_session,get_settings
    cfg.chatgpt_connector_enabled=True
    app.dependency_overrides[get_session]=lambda:session;app.dependency_overrides[get_settings]=lambda:cfg
    try:
        with TestClient(app) as client:
            h={'Authorization':'Bearer '+cfg.core_service_secret}
            assert client.post('/v1/chatgpt/read',json={'name':'notification_status','arguments':{}}).status_code==401
            for name,args in [('notification_status',{}),('checkin_context',{'kind':'morning','on':str(DAY)}),('finance_questions',{'on':str(DAY)})]:
                assert client.post('/v1/chatgpt/read',headers=h,json={'name':name,'arguments':args}).status_code==200
            preview=client.post('/v1/chatgpt/preview',headers=h,json={'request_id':'synthetic-http-checkin','items':[{'operation':'checkin_submit','parameters':{'kind':'morning','on':str(DAY),'response':'Synthetic HTTP response'}}]}).json()
            binding={k:preview[k] for k in ('action_id','fingerprint')}
            first=client.post('/v1/chatgpt/confirm',headers=h,json=binding)
            assert first.status_code==200
            assert client.post('/v1/chatgpt/confirm',headers=h,json=binding).json()==first.json()
            record=client.post('/v1/chatgpt/read',headers=h,json={'name':'checkin_context','arguments':{'kind':'morning','on':str(DAY)}}).json()['record']
            assert record['response']=='Synthetic HTTP response' and record['state']=='completed'
    finally:app.dependency_overrides.clear()

@pytest.mark.asyncio
async def test_real_telegram_short_reply_saves_only_dated_checkin(session,cfg,monkeypatch):
    from ahsan_os.services import telegram_checkins as tc
    from test_conversational_notes import update,process
    monkeypatch.setattr(tc,'utc_now',lambda:at('06:01'))
    monkeypatch.setattr(a,'utc_now',lambda:at('06:01'))
    async def unavailable(*args,**kwargs):raise RuntimeError('Synthetic unavailable model')
    monkeypatch.setattr('ahsan_os.services.turns.interpret_once',unavailable)
    a.schedule(session,cfg,at('06:00'));j=jobs(session)[0];deliver(session,cfg,j,at('06:00'),11)
    incoming=update('CA practice is my focus.',uid=2111,mid=2111,reply={'message_id':11})
    incoming['message']['date']=int(at('06:01').timestamp())
    result=await process(session,cfg,incoming)
    assert result['checkin_retained']
    record=a.checkin(session,cfg,'morning',DAY)
    assert record['response']=='CA practice is my focus.' and record['state']=='completed'
    assert not a.private_rows(session,cfg,'journal_record') and session.scalar(select(func.count()).select_from(Event))==0

def test_legacy_commitment_controls_preserved_and_shared_budget(session,cfg):
    from ahsan_os.models import Commitment
    from ahsan_os.services.checkins import schedule_due_checkins
    from ahsan_os.services.event_store import create_event
    from ahsan_os.schemas import EventCreate
    e,_=create_event(session,EventCreate(source='test',source_event_id='synthetic-reminder',event_type='activity',occurred_at_utc=at('10:00'),source_timezone='Asia/Karachi',operational_timezone='Asia/Karachi',privacy_class='non_sensitive',payload={},confidence=1),cfg)
    c=Commitment(event_id=e.event_id,title='Synthetic explicit scheduled item',pillar='personal',status='confirmed',scheduled_start_utc=at('11:00'),scheduled_end_utc=at('12:00'))
    session.add(c);session.commit()
    schedule_due_checkins(session,cfg,at('10:45'))
    assert session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.payload['commitment_id'].as_string()==c.commitment_id)) is not None
    a.schedule(session,cfg,at('15:00'));j=jobs(session)[-1]
    assert a.reserve_envelope(session,cfg,j,at('15:00'))
    budget=session.scalar(select(JobRun).where(JobRun.job_name=='accountability_budget'))
    budget.detail={**budget.detail,'jobs':[str(i) for i in range(15)]}
    assert not a.reserve_envelope(session,cfg,j,at('15:00'))

def test_subscription_candidates_are_not_posted_and_can_be_dismissed(session,cfg):
    from test_finance import preview,approve
    from ahsan_os.services import finance as f
    account=approve(session,cfg,preview(session,cfg,'finance_account',{'label':'Synthetic bank','kind':'bank','opening_balance_minor':100000,'opening_on':'2026-08-01'}))['result']['results'][0]['canonical']['record_id']
    for n,on in enumerate(['2026-08-15','2026-09-15','2026-10-15']):
        change(session,cfg,'finance_transaction',{'account_id':account,'kind':'expense','on':on,'amount_minor':300,'counterparty':'Synthetic matching card charge','external_reference':'synthetic-charge-'+str(n)})
    candidates=a.finance_context(session,cfg,DAY)['subscription_candidates'];assert len(candidates)==1
    count=len(f.rows(session,cfg,'transaction'))
    change(session,cfg,'finance_question',{'on':str(DAY),'kind':'subscription','candidate_id':candidates[0]['candidate_id'],'state':'dismissed','explanation':'Owner says unrelated charges.','source_reference':'Synthetic explicit owner decision'})
    assert a.finance_context(session,cfg,DAY)['subscription_candidates']==[] and len(f.rows(session,cfg,'transaction'))==count

def test_postgres_concurrent_scheduler_and_confirmation(pg_engine,cfg):
    barrier=Barrier(2)
    def schedule(_):
        with Session(pg_engine) as db:
            barrier.wait();n=a.schedule(db,cfg,at('06:00'));db.commit();return n
    with ThreadPoolExecutor(max_workers=2) as pool:assert sorted(pool.map(schedule,range(2)))==[0,1]
    with Session(pg_engine) as db:
        p=g.prepare(db,cfg,{'request_id':'synthetic-pg-confirm','items':[{'operation':'checkin_submit','parameters':{'kind':'morning','on':str(DAY),'response':'Synthetic concurrency response.'}}]});db.commit()
    barrier=Barrier(2)
    def confirm(_):
        with Session(pg_engine) as db:
            barrier.wait();r=g.confirm(db,cfg,p['action_id'],p['fingerprint']);db.commit();return r['result']
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(confirm,range(2)))
    assert results[0]==results[1]
    with Session(pg_engine) as db:assert len(a.private_rows(db,cfg,'checkin_record'))==1

def test_postgres_callback_retry_and_completion_during_delivery_retry(pg_engine,cfg,monkeypatch):
    monkeypatch.setattr(a,'utc_now',lambda:at('06:05'))
    with Session(pg_engine,expire_on_commit=False) as db:
        a.schedule(db,cfg,at('06:00'));j=jobs(db)[0];deliver(db,cfg,j,at('06:00'),71)
        slot=db.get(JobRun,j.payload['active_accountability_slots'][0]);token=slot.detail['callback_token']
        update={'update_id':712,'callback_query':{'id':'synthetic-pg-callback','from':{'id':cfg.telegram_allowed_user_id},'data':'an:s:'+token,'message':{'message_id':71,'chat':{'id':cfg.telegram_allowed_user_id,'type':'private'}}}}
    barrier=Barrier(2)
    def callback(_):
        with Session(pg_engine) as db:
            barrier.wait();r=a.callback(db,cfg,update);db.commit();return r
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(callback,range(2)))
    assert results[0]==results[1]
    with Session(pg_engine) as db:
        assert len(a.private_rows(db,cfg,'notification_callback'))==1
        a.schedule(db,cfg,at('07:05'));pending=next(j for j in jobs(db) if j.status=='pending')
        assert a.preflight(db,cfg,pending,at('07:05'))=='send';db.commit();pending_id=pending.job_id
    with Session(pg_engine) as db:change(db,cfg,'checkin_submit',{'kind':'morning','on':str(DAY),'response':'Synthetic cross-channel completion.'})
    with Session(pg_engine) as db:
        assert a.preflight(db,cfg,db.get(ProjectionOutbox,pending_id),at('07:06'))=='suppress'
        assert len(a.private_rows(db,cfg,'checkin_record'))==1
