"""Read-only acceptance of the exact separately approved October 19 batch."""
import json
from tools.backup_cloud_snapshot import ROOT
from tools.cloud_restore_access import access
from tools.resume_cloud_services import execute,COMMON

CODE=COMMON+'''
from sqlalchemy import text
from ahsan_os.services.delivery_receipts import delivery_receipt
identities=['57ff58be-251a-40df-9812-877ffbca450f','5ea1c72b-0166-4298-8ecf-5608642ba27e',
 'b2eb85e2-26f3-404a-9b40-40f8c64e21d0','3c0c38d7-5b34-427f-a071-869d548e207e','f34b8efa-2316-40bf-89c1-3defcde39e72']
with SessionLocal() as db:
    db.execute(text('SET TRANSACTION READ ONLY'))
    db.execute(text('SET LOCAL statement_timeout=15000'))
    action=db.get(CoachAction,'a602c4d3-5e9b-42ca-a3e2-b58a24a12790')
    rows=[]
    for identity in identities:
        e=db.get(Event,identity)
        assert e and e.user_id==settings.user_id
        awards=list(db.scalars(select(XPLedger).where(XPLedger.event_id==identity)))
        jobs=list(db.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,ProjectionOutbox.event_id==identity)))
        receipts=[delivery_receipt(db,settings,j.job_id) for j in jobs]
        rows.append({'event_id':identity,'canonical_date':str(e.operational_date),
            'evidence_date':e.payload.get('context_date') or e.payload.get('date') or e.payload.get('occurrence_date'),
            'precision':e.payload.get('occurrence_precision'),'actual_occurred_at':e.payload.get('actual_occurred_at'),
            'award_ids':[a.xp_id for a in awards],'xp':sum(float(a.points) for a in awards),
            'deliveries':[{'job_id':r['job_id'],'target':r['target'],'state':r['state'],
                'document_count':len(r.get('documents',[])),'error_category':r.get('error_category')} for r in receipts]})
    result={'action_state':action.status,'events':rows,'total_xp':sum(r['xp'] for r in rows),
        'device_download':'not_verified','read_only':True}
    db.rollback()
print(json.dumps(result))
'''

if __name__=='__main__':
    with access() as identity:result=execute(identity,CODE,timeout=60)
    (ROOT/'data/monitoring/final-backlog-20261020/approved-oct19-batch.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result))
