"""Approved consolidated smoke: deployed code, ephemeral synthetic DB, GETs and read-only metadata."""
import json
from pathlib import Path
from tools.backup_cloud_snapshot import ROOT
from tools.cloud_restore_access import access
from tools.resume_cloud_services import execute,COMMON

def guard(code):
    import textwrap
    return 'try:\n'+textwrap.indent(code,'    ')+'''\nexcept Exception as error:
    import json,traceback
    print(json.dumps({'audit_error':type(error).__name__,
        'sqlstate':getattr(getattr(error,'orig',None),'sqlstate',None),
        'locations':[{'function':r.name,'line':r.lineno} for r in traceback.extract_tb(error.__traceback__)[-3:]]}))
'''

def main():
    # Same synthetic script tested locally; it creates only an in-memory database.
    smoke=(ROOT/'tools/final_backlog_acceptance.py').read_text(encoding='utf-8')
    audit=COMMON+'''
from sqlalchemy import text
from ahsan_os.vault_models import JournalAttachment
from ahsan_os.services import chatgpt_gateway as g,journals
with SessionLocal() as db:
    db.execute(text('SET TRANSACTION READ ONLY'))
    db.execute(text('SET LOCAL statement_timeout=15000'))
    before=canonical_state(db)
    registered=[]
    for row in db.scalars(select(CoachAction).where(CoachAction.user_id==settings.user_id,
        CoachAction.action_type=='journal_record',CoachAction.status=='completed').limit(100)):
        p=g.unpack(row.proposal['ciphertext'],settings)
        registered.append({'on':p['on'],'summary_present':'summary' in p['documents']})
    sources=[];matches={'device_return':0,'os_development':0};decrypt_failures=0
    actions=list(db.scalars(select(CoachAction).where(CoachAction.user_id==settings.user_id,
        CoachAction.action_type=='chatgpt_change').order_by(CoachAction.created_at.desc()).limit(150)))
    for row in actions:
        try:p=g.unpack(row.proposal['ciphertext'],settings)
        except Exception:decrypt_failures+=1;continue
        for i in p.get('items',[]):
            v=i.get('parameters',{});op=i.get('operation')
            if op=='journal_save' and v.get('on')=='2026-10-19':
                sources.append({'state':row.status,'original_chars':len(v.get('text','')),
                    'approved_summary_present':bool(v.get('approved_summary'))})
            if row.status=='completed' and op=='log':
                s=v.get('summary','').lower()
                if 'motive' in s and ('device' in s or 'internet' in s):matches['device_return']+=1
                if 'ahsan' in s and ('development' in s or 'develop' in s):matches['os_development']+=1
    from datetime import datetime,timezone
    historical_photos=db.scalar(select(func.count()).select_from(JournalAttachment).where(
        JournalAttachment.user_id==settings.user_id,JournalAttachment.created_at<datetime(2026,10,18,tzinfo=timezone.utc)))
    action=db.get(CoachAction,'9562071b-98bf-4fc2-87ac-9d727f172913')
    clarification=db.get(CoachAction,'cce3e50b-7944-4667-8eea-c01b7b1886d3')
    repair_state=[]
    for identity in ['1d5361b7-a7e5-44b9-b7d0-c50b9439a3d2','530a707f-8b3c-40d2-8e4c-e0dddd101fa3',
        'caba2f8a-4ac6-4c71-b3c9-09d181b62d38','491e9dfe-5efd-4d2f-92b8-ee4635889085']:
        e=db.get(Event,identity);a=db.scalar(select(XPLedger).where(XPLedger.event_id==identity))
        repair_state.append({'event_id':identity,'date':str(e.operational_date),'award_id':a.xp_id,'points':str(a.points)})
    after=canonical_state(db)
    result={'canonical_before':before,'canonical_after':after,'unchanged_during_read':before==after,
        'registered_journals':registered,'oct19_journal_sources':sources,'source_decrypt_failures':decrypt_failures,
        'source_search_bound':150,'completed_activity_possible_matches':matches,
        'historical_photo_registered_count':historical_photos,
        'original_projection_release_state':action.status if action else None,
        'clarification_state':clarification.status if clarification else None,'existing_repairs':repair_state}
    db.rollback()
print(json.dumps(result))
'''
    with access() as identity:
        folder=ROOT/'data/monitoring/final-backlog-20261020';folder.mkdir(exist_ok=True)
        proof=folder/'production-synthetic-smoke.json'
        if proof.exists():synthetic=json.loads(proof.read_text(encoding='utf-8'))
        else:
            synthetic=execute(identity,smoke,timeout=90)
            proof.write_text(json.dumps(synthetic,indent=2),encoding='utf-8')
        metadata=execute(identity,guard(audit),timeout=60)
    folder=ROOT/'data/monitoring/final-backlog-20261020';folder.mkdir(exist_ok=True)
    (folder/'production-smoke.json').write_text(json.dumps({'synthetic':synthetic,'metadata':metadata},indent=2),encoding='utf-8')
    print(json.dumps({'synthetic':synthetic,'metadata':metadata}))

if __name__=='__main__':main()
