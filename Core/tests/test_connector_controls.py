import pytest
from sqlalchemy import select,func
from ahsan_os.services import chatgpt_gateway as g
from ahsan_os.models import Event,XPLedger,Profile
from test_conversational_notes import cloud

def plan(s,c,op,p,key):return g.prepare(s,c,{'request_id':key,'items':[{'operation':op,'parameters':p}]})
def confirm(s,c,p):return g.confirm(s,c,p['action_id'],p['fingerprint'])

def test_prayer_explicit_record_retry_and_correct(session,cloud):
    on=g.read(session,cloud,'workspace_controls',{})['operational_date']
    p=plan(session,cloud,'prayer_record',{'name':'dhuhr','state':'completed','on':on,'expected_revision':0},'synthetic-prayer');session.commit()
    assert session.scalar(select(func.count()).select_from(Event))==0
    r=confirm(session,cloud,p);session.commit();confirm(session,cloud,p);session.commit()
    assert r['result']['results'][0]['new_xp']==0
    assert session.scalar(select(func.count()).select_from(Event))==1
    assert session.scalar(select(func.count()).select_from(XPLedger))==0
    rows=g.read(session,cloud,'prayer_history',{'days':1})['days'][0]['prayers']
    assert rows['dhuhr']['state']=='completed' and rows['fajr']['state']=='unknown'
    with pytest.raises(ValueError):plan(session,cloud,'prayer_record',{'name':'dhuhr','state':'unknown','on':on,'expected_revision':0},'synthetic-stale')
    p=plan(session,cloud,'prayer_record',{'name':'dhuhr','state':'unknown','on':on,'expected_revision':1},'synthetic-correction');session.commit();confirm(session,cloud,p);session.commit()
    assert session.scalar(select(func.count()).select_from(Event))==2

def test_routine_preserves_private_policy_and_rejects_drift(session,cloud):
    current=g.read(session,cloud,'workspace_controls',{})
    p=plan(session,cloud,'routine_update',{'revision':current['routine_revision'],'changes':{'morning':'07:00'}},'synthetic-routine');session.commit()
    confirm(session,cloud,p);session.commit()
    after=g.read(session,cloud,'workspace_controls',{})
    assert after['routine']['morning']=='07:00'
    assert after['routine']['private_telegram_recall']==current['routine']['private_telegram_recall']
    assert after['permissions']==current['permissions']
    with pytest.raises(ValueError):plan(session,cloud,'routine_update',{'revision':current['routine_revision'],'changes':{'evening':'19:00'}},'synthetic-old-revision')
    with pytest.raises(ValueError):plan(session,cloud,'routine_update',{'revision':after['routine_revision'],'changes':{'private_telegram_recall':True}},'synthetic-forged-privacy')

def test_prayer_preferences_require_choices_and_confirmation(session,cloud):
    original=g.read(session,cloud,'workspace_controls',{})['prayer_preferences']
    with pytest.raises(ValueError):plan(session,cloud,'prayer_preferences',{'expected_version':1,'preferences':{'reminders':['fajr']}},'synthetic-missing-preferences')
    raw={**original,'city':'Karachi','country':'Pakistan','method':1,'school':1,'reminders':['dhuhr']}
    p=plan(session,cloud,'prayer_preferences',{'expected_version':1,'preferences':raw},'synthetic-prayer-preferences');session.commit()
    assert g.read(session,cloud,'workspace_controls',{})['prayer_preferences']==original
    confirm(session,cloud,p);session.commit()
    assert g.read(session,cloud,'workspace_controls',{})['prayer_preferences']['version']==2
    with pytest.raises(ValueError):plan(session,cloud,'prayer_snooze',{'expected_version':2,'name':'fajr','minutes':10},'synthetic-not-enabled')

def test_revoked_policy_prevents_controls(session,cloud):
    from ahsan_os.services.permissions import save_policy
    r=g.read(session,cloud,'workspace_controls',{})
    p=plan(session,cloud,'routine_update',{'revision':r['routine_revision'],'changes':{'morning':'08:00'}},'synthetic-revoked');session.commit()
    save_policy(session,cloud,{'routine_outreach':False},1);session.commit()
    with pytest.raises(ValueError):confirm(session,cloud,p)
    assert g.read(session,cloud,'workspace_controls',{})['routine']['morning']=='06:00'

def test_all_existing_bounded_read_services_accessible(session,cloud):
    for name in ('get_gamification','get_health_status','get_insight_evidence','get_data_coverage','get_regime','get_pillar_summary'):
        assert isinstance(g.read(session,cloud,name,{}),dict)

def test_timing_lookup_does_not_enable_or_store_preferences(session,cloud,monkeypatch):
    before=g.read(session,cloud,'workspace_controls',{})
    monkeypatch.setattr('ahsan_os.services.prayers.preview_timings',lambda p:{'saved':False,'status':'unavailable'})
    assert g.read(session,cloud,'prayer_timings',{})['saved'] is False
    assert g.read(session,cloud,'workspace_controls',{})['prayer_preferences']==before['prayer_preferences']

def test_historical_activity_uses_actual_date_not_submission(session,cloud):
    p=plan(session,cloud,'log',{'pillar':'personal','status':'completed','summary':'Synthetic historical errand','occurred_at':'2026-10-10T13:00:00+05:00','source_timezone':'Asia/Karachi'},'synthetic-historical-log');session.commit()
    result=confirm(session,cloud,p);session.commit()
    event=session.get(Event,result['result']['results'][0]['event_id'])
    assert event.operational_date.isoformat()=='2026-10-10'
    assert event.source_timezone=='Asia/Karachi'
    award=session.scalar(select(XPLedger).where(XPLedger.event_id==event.event_id))
    assert award.operational_date==event.operational_date
    confirm(session,cloud,p);session.commit()
    assert session.scalar(select(func.count()).select_from(XPLedger))==1

def test_connector_rejects_naive_activity_timestamp(session,cloud):
    with pytest.raises(ValueError):plan(session,cloud,'log',{'pillar':'personal','status':'completed','summary':'Synthetic','occurred_at':'2026-10-10T13:00:00'},'synthetic-naive-log')
