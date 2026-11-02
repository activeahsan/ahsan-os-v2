import pytest
from sqlalchemy import select,func
from ahsan_os.models import CoachAction,Event
from ahsan_os.services import chatgpt_gateway as g,journals
from tools.final_backlog_acceptance import run
from test_conversational_notes import cloud

def test_consolidated_workflow(session,cloud):
    assert run(session,cloud)['retry_no_duplicate_effects']

@pytest.mark.parametrize('p',[
    {'occurred_on':'2026-10-19','occurred_at':'2026-10-19T10:00:00+05:00'},
    {'occurred_on':'2099-01-01'},
    {'occurred_on':'2026-10-19','metric':'steps','value':100},
    {'occurred_on':'2026-10-19','source_timezone':'Invalid/Zone'},
])
def test_date_only_rejects_ambiguous_or_false_precision(session,cloud,p):
    with pytest.raises((ValueError,KeyError)):
        g.prepare(session,cloud,{'request_id':'date-invalid-001','items':[{'operation':'log','parameters':{
            'pillar':'personal','status':'completed','summary':'Synthetic',**p}}]})
    assert session.scalar(select(func.count()).select_from(Event))==0

def test_summary_rechecks_original_revision_and_no_legacy_registration(session,cloud):
    p=g.prepare(session,cloud,{'request_id':'original-summary-001','items':[{'operation':'journal_save',
        'parameters':{'on':'2026-10-19','text':'Exact original.'}}]});session.commit()
    j=g.confirm(session,cloud,p['action_id'],p['fingerprint'])['result']['results'][0]['journal_id'];session.commit()
    with pytest.raises(ValueError):journals.validate_summary(session,cloud,{'journal_id':j,'expected_original_revision':2,'approved_summary':'Summary'})
    with pytest.raises(ValueError):journals.registry(session,cloud,'legacy-note-id')
    assert journals.read(session,cloud,j)['revision']==1
