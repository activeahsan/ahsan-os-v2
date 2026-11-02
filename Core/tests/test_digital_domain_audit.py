"""Retained synthetic evidence, actual API/gateway. Providers denied by conftest."""
from datetime import timedelta,datetime,timezone
from sqlalchemy import select,func,insert
import pytest
from ahsan_os.models import CoachAction,Event,XPLedger,Profile
from ahsan_os.services import digital_activity as d,digital_domain_audit as audit,chatgpt_gateway as g
from ahsan_os.services.permissions import save_policy
from test_conversational_notes import cloud
from test_digital_activity import START,enrolled,change

ARGS={'date_from':'2026-10-20','date_to':'2026-10-20'}
def batch(session,s,device,start,parts,key):
    segments=[];at=start
    for domain,microseconds,state in parts:
        end=at+timedelta(microseconds=microseconds)
        segments.append({'start':at.isoformat(),'end':end.isoformat(),'state':state,
            'app':'chrome.exe' if domain else '', 'domain':domain,'changes':1});at=end
    payload={'start':start.isoformat(),'end':at.isoformat(),'segments':segments,
        'policy_revision':0,'browser_available':True,'source':'activitywatch'}
    row=CoachAction(user_id=s.user_id,action_type='digital_batch',status='completed',idempotency_key='synthetic:'+key,
        proposal={'device_id':device,'start':start.isoformat(),'end':at.isoformat(),'fingerprint':key,'ciphertext':d.pack(payload,s)})
    session.add(row);session.flush();return row
def setup(session,s):return enrolled(session,s)['device_id']
def rules(session,s):
    p=d.policy(session,s);p['categories'].append('Adult Content')
    p['rules']=[{'app':'chrome.exe','domain':'','category':'Work / Ahsan OS Development'},
        {'app':'','domain':'adult.example','category':'Adult Content'}]
    change(session,s,'digital_policy',p,'synthetic-rules');return d.policy(session,s)

def test_all_domains_pages_subseconds_and_no_writes(session,cloud):
    device=setup(session,cloud);start=START+timedelta(minutes=5)
    batch(session,cloud,device,start,[(f'd{n:02}.example',43000,'active') for n in range(27)],'all-domains');session.commit()
    before=session.scalar(select(func.count()).select_from(CoachAction));seen=[];cursor=None
    while True:
        args={**ARGS,'limit':7,**({'cursor':cursor} if cursor else {})}
        result=g.read(session,cloud,'digital_domain_audit',args);seen.extend(result['domains']);cursor=result['next_cursor']
        assert result['total_matching_domains']==27 and result['total_matching_microseconds']==27*43000
        if not cursor:break
    assert len(seen)==27 and len({r['domain'] for r in seen})==27
    assert all(r['measured_seconds']=='0.043' and r['measured_microseconds']==43000 for r in seen)
    assert before==session.scalar(select(func.count()).select_from(CoachAction))
    assert session.scalar(select(func.count()).select_from(Event))==session.scalar(select(func.count()).select_from(XPLedger))==0

def test_domain_priority_suffix_and_existing_dashboard_reclassification(session,cloud):
    device=setup(session,cloud);p=rules(session,cloud)
    batch(session,cloud,device,START+timedelta(minutes=5),[('www.adult.example',55759000,'active'),('adult.example',43000,'active')],'adult')
    session.commit()
    result=audit.read(session,cloud,{**ARGS,'category':'Adult Content','policy_revision':1})
    assert result['total_matching_microseconds']==55802000 and result['total_matching_domains']==2
    assert all(r['classification_basis']=='approved_owner_rule' for r in result['domains'])
    assert all(r['domain_classification_basis']==['approved_domain_rule'] for r in result['domains'])
    current=d.read(session,cloud,ARGS)
    assert next(r for r in current['categories'] if r['name']=='Adult Content')['seconds']==pytest.approx(55.802)
    assert d.classify({'app':'chrome.exe','domain':'adult.example.unrelated.example'},p)=='Work / Ahsan OS Development'
    assert d.policy(session,cloud)==p  # read reclassification does not rewrite policy or evidence
    assert d.unpack(session.scalar(select(CoachAction).where(CoachAction.action_type=='digital_batch')).proposal['ciphertext'],cloud)['policy_revision']==0

def test_complete_evidence_beyond_500_timeline_and_10000_batch_read_caps(session,cloud):
    device=setup(session,cloud);start=START+timedelta(minutes=5)
    for i in range(3):
        batch(session,cloud,device,start+timedelta(minutes=i*5),[(f'd{n:03}.example',100000,'active') for n in range(200)],str(i))
    outside=START-timedelta(days=3)
    session.execute(insert(CoachAction),[{'user_id':cloud.user_id,'action_type':'digital_batch','status':'completed',
        'idempotency_key':'outside-'+str(n),'proposal':{'device_id':device,'start':outside.isoformat(),'end':(outside+timedelta(minutes=5)).isoformat()}} for n in range(10001)])
    session.commit()
    r=audit.read(session,cloud,ARGS)
    assert r['coverage']['retained_batches']==3 and r['coverage']['retained_segments']==600
    assert r['total_matching_domains']==200 and r['total_matching_microseconds']==60000000
    assert next(v for v in r['domains'] if v['domain']=='d000.example')['observed_segment_count']==3

def test_sessions_short_returns_gap_and_daily_boundaries(session,cloud):
    device=setup(session,cloud);start=START+timedelta(minutes=5)
    for i,(offset,duration) in enumerate([(0,43000),(60,55759000),(600,1000000)]):
        batch(session,cloud,device,start+timedelta(seconds=offset),[('returns.example',duration,'active')],str(i))
    session.commit();r=audit.read(session,cloud,ARGS)['domains'][0]
    assert r['observed_segment_count']==3 and r['estimated_sessions']==2 and r['estimated_daily_returns']==1
    assert audit.read(session,cloud,{**ARGS,'session_gap_minutes':15})['domains'][0]['estimated_sessions']==1
    batch(session,cloud,device,START+timedelta(days=1,minutes=4,seconds=59),[('boundary.example',2000000,'active')],'midnight');session.commit()
    r=audit.read(session,cloud,{'date_from':'2026-10-20','date_to':'2026-10-21','domain':'boundary.example'})['domains'][0]
    assert [day['measured_microseconds'] for day in r['daily']]==[1000000,1000000]
    assert r['observed_segment_count']==1 and r['estimated_sessions']==1

def test_idle_media_unknown_exclusions_and_overlap(session,cloud):
    device=setup(session,cloud);start=START+timedelta(minutes=5)
    parts=[('states.example',43000,'active'),('states.example',1000000,'input_idle'),('states.example',2000000,'passive_media'),('',3000000,'unknown')]
    batch(session,cloud,device,start,parts,'one');batch(session,cloud,device,start,parts,'duplicate')
    session.commit();r=audit.read(session,cloud,ARGS);row=r['domains'][0]
    assert row['measured_microseconds']==3043000 and row['observed_segment_count']==3
    assert row['states_microseconds']=={'active':43000,'input_idle':1000000,'passive_media':2000000}
    assert r['coverage']['daily'][0]['states_microseconds']['unknown']==3000000
    # Conflicting same-PC domain observations are unknown, not attributed twice.
    batch(session,cloud,device,start,[('conflict.example',43000,'active')],'conflict');session.commit()
    r=audit.read(session,cloud,ARGS)
    assert r['coverage']['daily'][0]['conflicting_overlap_microseconds']==43000
    assert r['total_matching_microseconds']==3000000
    p=d.policy(session,cloud);p['exclude_domains']=['states.example']
    change(session,cloud,'digital_policy',p,'synthetic-exclude')
    r=audit.read(session,cloud,ARGS)
    assert r['domains']==[] and r['coverage']['daily'][0]['states_microseconds']['excluded']==3000000

def test_cursor_bound_owner_filters_policy_and_snapshot(session,cloud):
    device=setup(session,cloud);batch(session,cloud,device,START+timedelta(minutes=5),[(f'd{n}.example',43000,'active') for n in range(3)],'cursor');session.commit()
    cursor=audit.read(session,cloud,{**ARGS,'limit':1})['next_cursor']
    for args in ({**ARGS,'cursor':cursor,'domain':'d0.example'},{**ARGS,'cursor':cursor+'x'}):
        with pytest.raises(ValueError):audit.read(session,cloud,args)
    with pytest.raises(ValueError):audit.read(session,cloud.model_copy(update={'user_id':'foreign'}),{**ARGS,'cursor':cursor})
    p=d.policy(session,cloud);change(session,cloud,'digital_policy',p,'policy-change')
    with pytest.raises(ValueError):audit.read(session,cloud,{**ARGS,'cursor':cursor})

def test_category_filter_counts_only_matching_intervals_unknown_domains(session,cloud):
    device=setup(session,cloud);p=rules(session,cloud)
    # app-qualified rule: the same domain can legitimately have distinct labels.
    p['rules'][1]['app']='chrome.exe';p['rules'].append({'domain':'adult.example','app':'reader.exe','category':'Reading / Learning'})
    profile=session.get(Profile,cloud.user_id);profile.profile_data={**profile.profile_data,'digital_policy':d.pack(p,cloud)}
    one=batch(session,cloud,device,START+timedelta(minutes=5),[('adult.example',43000,'active')],'first')
    two=batch(session,cloud,device,START+timedelta(minutes=6),[('adult.example',1000000,'active'),('unknown.example',43000,'active')],'second')
    body=d.unpack(two.proposal['ciphertext'],cloud);body['segments'][0]['app']='reader.exe';body['segments'][1]['app']='unknown.exe'
    two.proposal={**two.proposal,'ciphertext':d.pack(body,cloud)};session.commit()
    assert audit.read(session,cloud,{**ARGS,'category':'Adult Content'})['total_matching_microseconds']==43000
    assert audit.read(session,cloud,{**ARGS,'domain':'unknown.example'})['domains'][0]['classification_basis']=='unclassified'

def test_authenticated_api_and_empty_evidence(session,cloud):
    from fastapi.testclient import TestClient
    from ahsan_os.api import app,get_session,get_settings
    setup(session,cloud);session.commit();r=audit.read(session,cloud,ARGS)
    assert not r['domains'] and r['coverage']['domain_observation_status']=='unknown_or_no_permitted_domain_evidence'
    assert r['coverage']['daily'][0]['untracked_microseconds']==86400000000
    app.dependency_overrides[get_session]=lambda:session;app.dependency_overrides[get_settings]=lambda:cloud
    try:
        with TestClient(app) as c:
            path='/v1/digital-activity/domain-audit'
            assert c.get(path,params=ARGS).status_code==401
            assert c.get(path,params=ARGS,headers={'Authorization':'Bearer '+cloud.core_service_secret}).status_code==200
            save_policy(session,cloud,{'read_records':False},1);session.commit()
            assert c.get(path,params=ARGS,headers={'Authorization':'Bearer '+cloud.core_service_secret}).status_code==422
    finally:app.dependency_overrides.clear()

def test_current_privacy_and_cross_device_gross_time(session,cloud):
    first=setup(session,cloud)
    second=change(session,cloud,'digital_enroll',{'label':'Second synthetic PC','own_windows_user_consent':True},'second-device')[0]['device_id']
    for i,device in enumerate((first,second)):
        batch(session,cloud,device,START+timedelta(minutes=5),[('separate.example',43000,'active')],'pc-'+str(i))
    session.commit();r=audit.read(session,cloud,ARGS)
    assert r['total_matching_microseconds']==86000 and r['domains'][0]['estimated_sessions']==2
    assert audit.read(session,cloud,{**ARGS,'device_id':first})['total_matching_microseconds']==43000
    p=d.policy(session,cloud);p['share_domains']=False
    change(session,cloud,'digital_policy',p,'hide-domains')
    assert audit.read(session,cloud,ARGS)['domains']==[]

def test_cursor_expiry_snapshot_change_and_new_arrival_watermark(session,cloud,monkeypatch):
    device=setup(session,cloud);row=batch(session,cloud,device,START+timedelta(minutes=5),[(f'd{n}.example',43000,'active') for n in range(3)],'stable');session.commit()
    first=audit.read(session,cloud,{**ARGS,'limit':1});cursor=first['next_cursor']
    # New uploads after the watermark do not shuffle an ongoing inventory.
    batch(session,cloud,device,START+timedelta(minutes=6),[('arrived-later.example',43000,'active')],'later');session.commit()
    assert audit.read(session,cloud,{**ARGS,'cursor':cursor})['total_matching_domains']==3
    now=audit.utc_now();monkeypatch.setattr(audit,'utc_now',lambda:now+timedelta(minutes=31))
    with pytest.raises(ValueError):audit.read(session,cloud,{**ARGS,'cursor':cursor})
    monkeypatch.setattr(audit,'utc_now',lambda:now)
    row.proposal={**row.proposal,'fingerprint':'changed-source'};session.commit()
    with pytest.raises(ValueError):audit.read(session,cloud,{**ARGS,'cursor':cursor})

def test_ingestion_500_limit_rejects_rather_than_truncates():
    start=START+timedelta(minutes=5);at=start;segments=[]
    for n in range(501):
        end=at+timedelta(microseconds=1) if n<500 else start+timedelta(minutes=5)
        segments.append({'start':at.isoformat(),'end':end.isoformat(),'state':'active','app':'chrome.exe','domain':'dense.example','changes':0});at=end
    with pytest.raises(ValueError):d.Batch.model_validate({'start':start,'end':at,'policy_revision':0,'segments':segments})

def test_specific_domain_suffix_precedence_without_external_labels():
    p=d.Policy(revision=1).model_dump();p['rules']=[
        {'app':'chrome.exe','domain':'','category':'Work / Ahsan OS Development'},
        {'app':'','domain':'example.org','category':'Other / Unclassified'},
        {'app':'','domain':'learn.example.org','category':'Reading / Learning'}]
    assert d.classify({'app':'chrome.exe','domain':'learn.example.org'},p)=='Reading / Learning'
    assert d.classify({'app':'chrome.exe','domain':'learn.example.org.unrelated.org'},p)=='Work / Ahsan OS Development'

def test_nonbrowser_legacy_tags_are_not_claimed_as_foreground_visits(session,cloud):
    from test_digital_activity import bridge,event
    assert bridge.VERSION=='1' # Heartbeat and batch protocol remain backward compatible.
    device=setup(session,cloud);rules(session,cloud)
    row=batch(session,cloud,device,START+timedelta(minutes=5),[('adult.example',43000,'active')],'legacy-nonbrowser')
    payload=d.unpack(row.proposal['ciphertext'],cloud);payload['segments'][0]['app']='explorer.exe'
    row.proposal={**row.proposal,'ciphertext':d.pack(payload,cloud)};session.commit()
    result=audit.read(session,cloud,{**ARGS,'category':'Adult Content'});domain=result['domains'][0]
    assert domain['recorded_tag_microseconds']==43000 and domain['measured_microseconds']==0
    assert domain['attribution']=='unverified_nonbrowser_only' and domain['estimated_sessions']==0
    assert domain['foreground_application_evidence']==['explorer.exe']
    assert domain['earliest_browser_compatible_at'] is None and domain['latest_browser_compatible_end_at'] is None
    assert domain['recorded_tag_estimated_sessions']==1
    assert not d.read(session,cloud,ARGS)['top_domains']
    assert not any(x['name']=='Adult Content' for x in d.read(session,cloud,ARGS)['categories'])
    start=START+timedelta(minutes=5)
    web=[{**event(start,url='https://adult.example/private',incognito=False,audible=True),'_bucket':'aw-watcher-web-chrome'}]
    forward=bridge.aggregate(start,start+timedelta(minutes=5),[event(start,app='explorer.exe')],
        [event(start,status='afk')],web,d.Policy(revision=0).model_dump())
    assert forward['segments'][0]['domain']=='' and forward['segments'][0]['state']=='input_idle'
