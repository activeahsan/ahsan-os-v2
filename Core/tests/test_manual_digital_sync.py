"""Manual upload requests do not alter collection permission, timing or evidence."""
import pytest
from ahsan_os.models import CoachAction
from ahsan_os.services import digital_activity as d
from test_conversational_notes import cloud
from test_digital_activity import enrolled


def test_request_coalesces_and_preserves_revision_and_policy(session,cloud):
    device=enrolled(session,cloud);row=session.get(CoachAction,device['device_id'])
    revision=row.proposal['revision'];policy=d.policy(session,cloud)
    first=d.request_sync(session,cloud,row.action_id);session.commit()
    assert first['state']=='requested'
    assert d.request_sync(session,cloud,row.action_id)==first
    assert row.proposal['revision']==revision and d.policy(session,cloud)==policy
    assert d.device_config(session,cloud,row)['sync_request']['request_id']==first['request_id']
    with pytest.raises(ValueError):d.sync_result(session,cloud,row,{'request_id':'wrong','state':'caught_up'})
    d.sync_result(session,cloud,row,{'request_id':first['request_id'],'state':'caught_up'})
    finished=row.proposal['sync_request'].copy()
    d.sync_result(session,cloud,row,{'request_id':first['request_id'],'state':'uploaded'})
    assert row.proposal['sync_request']==finished
    assert finished['interval_through'] is None


@pytest.mark.parametrize('state',['paused','revoked'])
def test_sync_cannot_resume_collector(session,cloud,state):
    device=enrolled(session,cloud);row=session.get(CoachAction,device['device_id']);row.status=state;session.flush()
    with pytest.raises(ValueError):d.request_sync(session,cloud,row.action_id)
    assert row.status==state


def test_http_sync_rejects_unauthenticated_and_wrong_scope(session,cloud):
    from fastapi.testclient import TestClient
    from ahsan_os.api import app,get_session,get_settings
    registration=enrolled(session,cloud)
    app.dependency_overrides[get_session]=lambda:session;app.dependency_overrides[get_settings]=lambda:cloud
    try:
        client=TestClient(app);path='/v1/digital-activity/sync/'+registration['device_id']
        assert client.post(path).status_code==401
        assert client.post(path,headers={'Authorization':'Bearer '+registration['pairing_token']}).status_code==401
        result=client.post(path,headers={'Authorization':'Bearer '+cloud.core_service_secret})
        assert result.status_code==200
        assert client.post('/v1/digital-activity/sync-result',headers={'Authorization':'Bearer '+registration['pairing_token']},
            json={'request_id':result.json()['request_id'],'state':'caught_up'}).status_code==200
    finally:app.dependency_overrides.clear()
