"""Queue only the latest published weekly review for the restored notebook.

This explicit release action does not publish reports, send notifications, retry
historical jobs or modify frozen report content. The worker owns materialization.
"""
import argparse
import json
import os
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'Core'))
from host import load


def main(manifest):
    m,state,c,key=load(Path(manifest));os.environ.update(c['api'])
    from ahsan_os.settings import Settings
    from ahsan_os.models import ReportPeriod, ReportRevision
    from ahsan_os.services.event_store import queue_projection
    from ahsan_os.services.owner_lock import lock_owner
    from sqlalchemy import create_engine,select
    from sqlalchemy.orm import Session
    s=Settings(_env_file=None)
    with Session(create_engine(s.database_url,hide_parameters=True)) as db:
        lock_owner(db,s.user_id)
        report=db.scalar(select(ReportPeriod).where(ReportPeriod.user_id==s.user_id,
            ReportPeriod.period_type=='weekly',ReportPeriod.published_at.is_not(None)).order_by(ReportPeriod.period_end.desc()).limit(1))
        if not report:raise ValueError('No published weekly review')
        revision=db.scalar(select(ReportRevision).where(ReportRevision.report_id==report.report_id).order_by(ReportRevision.revision_number.desc()).limit(1))
        if not revision:raise ValueError('Published revision missing')
        job=queue_projection(db,event_id=None,user_id=s.user_id,target='obsidian',job_type='report_mirror',
            payload={'report_id':report.report_id,'revision_id':revision.revision_id},dedupe_key='report-mirror:'+revision.revision_id)
        db.commit()
        print(json.dumps({'queued_job_id':job.job_id,'period_start':str(report.period_start),'period_end':str(report.period_end),'status':job.status,'notification_sent':False}))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--manifest',required=True);a=p.parse_args();main(a.manifest)
