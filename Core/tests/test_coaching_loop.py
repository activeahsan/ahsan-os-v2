from datetime import date, timedelta, datetime, timezone
import pytest
from sqlalchemy import select, func
from ahsan_os.models import CoachAction, XPLedger, ReportPeriod, ReportRevision, utc_now
from ahsan_os.services import chatgpt_gateway as g
from ahsan_os.services.coaching_loop import context, quests
from test_conversational_notes import cloud
from test_dashboard_repairs import measurement


def change(db,s,p,key):
    preview=g.prepare(db,s,{'request_id':key,'items':[{'operation':'quest_change','parameters':p}]})
    db.commit()
    result=g.confirm(db,s,preview['action_id'],preview['fingerprint'])
    db.commit()
    return result['result']['results'][0],preview


def params(s,**extra):
    return {'title':'Synthetic calls target','kind':'main','pillar':'business',
        'start_on':str(utc_now().date()),'expires_at':(utc_now()+timedelta(hours=10)).isoformat(),
        'metric':'business.calls','unit':'count','measurement_source':'self_report',
        'target':20,**extra}


def test_quest_requires_confirm_and_exact_retries_no_xp(session,cloud):
    p=g.prepare(session,cloud,{'request_id':'quest-approval-only','items':[{'operation':'quest_change','parameters':params(cloud)}]})
    session.commit()
    assert not quests(session,cloud,{})['quests']
    result=g.confirm(session,cloud,p['action_id'],p['fingerprint']);session.commit()
    assert g.confirm(session,cloud,p['action_id'],p['fingerprint'])==g.receipt(session,cloud,p['action_id'])
    assert len(quests(session,cloud,{})['quests'])==1
    assert session.scalar(select(func.count()).select_from(XPLedger))==0


def test_limits_stale_revisions_atomic_batch_and_expiry(session,cloud):
    a,p=change(session,cloud,params(cloud),'quest-main-one')
    with pytest.raises(ValueError,match='one main'):
        g.prepare(session,cloud,{'request_id':'quest-main-two','items':[{'operation':'quest_change','parameters':params(cloud)}]})
    session.rollback()
    for i in range(2):change(session,cloud,params(cloud,kind='side'),'quest-side-'+str(i))
    with pytest.raises(ValueError,match='one main'):
        g.prepare(session,cloud,{'request_id':'quest-side-third','items':[{'operation':'quest_change','parameters':params(cloud,kind='side')}]})
    session.rollback()
    with pytest.raises(ValueError,match='revision'):
        change(session,cloud,params(cloud,quest_id=a['quest_id'],expected_revision=0,state='paused'),'quest-stale-id')
    session.rollback()
    with pytest.raises(ValueError,match='expired'):
        change(session,cloud,params(cloud,quest_id=a['quest_id'],expected_revision=1,expires_at=(utc_now()-timedelta(seconds=1)).isoformat()),'quest-expired-id')


def test_context_paginated_no_substitution_and_changed_evidence_cursor(session,cloud):
    measurement(session,cloud,'calls',30,pillar='business')
    measurement(session,cloud,'time_in_bed',3,pillar='health',unit='hours')
    session.commit()
    q={'date_from':'2026-10-01','date_to':'2026-10-31','limit':1,'outcome':'business.calls'}
    first=context(session,cloud,q)
    assert first['total_metric_records']==2 and first['next_cursor']
    second=context(session,cloud,{**q,'cursor':first['next_cursor']})
    assert {r['name'] for r in first['metrics']+second['metrics']}=={'business.calls','time_in_bed'}
    assert all(x['preceding_measured_sleep'] is None for x in first['preceding_sleep']+second['preceding_sleep'])
    measurement(session,cloud,'steps',100,pillar='health');session.commit()
    with pytest.raises(ValueError,match='Evidence changed'):context(session,cloud,{**q,'cursor':first['next_cursor']})


def test_completion_needs_current_matching_evidence(session,cloud):
    result,_=change(session,cloud,params(cloud),'quest-completion-new')
    p=params(cloud,quest_id=result['quest_id'],expected_revision=1,state='completed')
    # Preserve the exact expiry from the accepted quest, not a later generated timestamp.
    stored=quests(session,cloud,{})['quests'][0]
    p={k:v for k,v in stored.items() if k not in {'progress','revision'}}
    p.update(expected_revision=1,state='completed')
    with pytest.raises(ValueError,match='evidence'):change(session,cloud,p,'quest-no-evidence')


def test_cross_owner_quest_not_available(session,cloud):
    result,_=change(session,cloud,params(cloud),'quest-owner-only')
    other=cloud.model_copy(update={'user_id':'other'})
    assert quests(session,other,{})['quests']==[]
    with pytest.raises(ValueError,match='unavailable'):
        change(session,other,params(other,quest_id=result['quest_id'],expected_revision=1),'quest-wrong-owner')


def test_qualifying_completion_readback_and_no_duplicate_xp(session,cloud):
    result,_=change(session,cloud,params(cloud),'quest-success-new')
    event,_=measurement(session,cloud,'calls',25,pillar='business',at=utc_now()-timedelta(minutes=1))
    session.commit()
    q=quests(session,cloud,{})['quests'][0]
    assert q['progress']['observed']==25
    p={k:v for k,v in q.items() if k not in {'progress','revision'}}
    p.update(expected_revision=1,state='completed',evidence_event_ids=[event.event_id])
    result,preview=change(session,cloud,p,'quest-success-finish')
    assert result['state']=='completed' and result['new_xp']==0
    assert quests(session,cloud,{})['quests'][0]['state']=='completed'
    g.confirm(session,cloud,preview['action_id'],preview['fingerprint']);session.commit()
    assert session.scalar(select(func.count()).select_from(XPLedger))==0


def test_review_save_separate_report_unchanged_and_mirror_idempotent(session,cloud):
    from ahsan_os.services.reporting import ensure_weekly_period,publish_report
    from ahsan_os.services.coaching_reports import mirror_report
    from ahsan_os.services.cloud_vault import read_document
    from ahsan_os.vault_models import CloudVault,VaultRevision,VaultDocument
    from copy import deepcopy
    report=ensure_weekly_period(session,cloud,datetime(2026,10,4,12,tzinfo=timezone.utc))
    revision=publish_report(session,report);session.commit()
    original=deepcopy(revision.content)
    first=mirror_report(session,cloud,report,revision);session.commit()
    assert mirror_report(session,cloud,report,revision)==first
    p=g.prepare(session,cloud,{'request_id':'coaching-review-example','items':[{'operation':'coaching_review_save','parameters':{
        'report_id':report.report_id,'revision_id':revision.revision_id,'input_hash':revision.input_hash,
        'text':'Synthetic owner-approved analysis. Evidence is incomplete; no causal conclusion.'}}]});session.commit()
    receipt=g.confirm(session,cloud,p['action_id'],p['fingerprint']);session.commit()
    saved=receipt['result']['results'][0]
    v=session.scalar(select(CloudVault))
    assert read_document(session,v.vault_id,saved['document']['document_id'],cloud)['content'].startswith('Synthetic owner-approved')
    assert revision.content==original and saved['new_xp']==0
    refs=context(session,cloud,{'date_from':str(report.period_start),'date_to':str(report.period_end)})['approved_review_documents']
    assert refs[0]['document_id']==saved['document']['document_id']
    with pytest.raises(ValueError,match='changed'):
        g.prepare(session,cloud,{'request_id':'coaching-review-bad-hash','items':[{'operation':'coaching_review_save','parameters':{
            'report_id':report.report_id,'revision_id':revision.revision_id,'input_hash':'0'*64,'text':'Synthetic'}}]})


def test_focus_observations_exclude_idle_conflicts_and_do_not_export_names(session,cloud,monkeypatch):
    from types import SimpleNamespace
    from ahsan_os.services.coaching_loop import focus_context
    from ahsan_os.services import digital_domain_audit as audit,digital_activity as digital
    segments=[]
    for i,(app,state,conflict) in enumerate([('A','active',False),('B','active',False),('A','active',False),('A','input_idle',False),('A','active',False),('B','active',True)]):
        segments.append((i*10000000,(i+1)*10000000,{'app':app,'domain':'example.invalid','state':state},[],conflict))
    monkeypatch.setattr(audit,'observed',lambda *a:([SimpleNamespace(action_id='synthetic-device')],{'synthetic-device':[]},{},0,60000000))
    monkeypatch.setattr(audit,'disjoint',lambda *a:segments)
    monkeypatch.setattr(digital,'policy',lambda *a:{'share_domains':True})
    monkeypatch.setattr(digital,'excluded',lambda *a:False)
    monkeypatch.setattr(digital,'domain_foreground_compatible',lambda *a:True)
    result=focus_context(session,cloud,SimpleNamespace(date_from=date(2026,10,1),date_to=date(2026,10,1)))
    assert result['adjacent_foreground_switches']==2 and result['estimated_returns']==2
    assert result['states_seconds']=={'active':40,'input_idle':10,'unknown':10}
    assert 'example.invalid' not in str(result)
