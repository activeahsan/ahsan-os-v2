"""Queue missing projections for current retained HealthySync evidence only.

Never retry an existing job, re-import measurements, drain a queue or touch legacy
blocked jobs. Default dry-run; --apply is an explicit operator action.
"""
import argparse,json,os,sys
from datetime import date,timedelta
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'Core'))
from host import load

def repair(path,apply=False,date_labels=False):
    from sqlalchemy import create_engine,select
    from sqlalchemy.orm import Session
    from ahsan_os.settings import Settings
    from ahsan_os.models import Event,ProjectionOutbox
    from ahsan_os.services.dashboard import clock_metadata
    from ahsan_os.services.metric_resolution import resolve_metrics
    from ahsan_os.services.event_store import queue_projection
    _,_,config,_=load(path);old=os.environ.copy()
    try:os.environ.update(config['api']);s=Settings(_env_file=None)
    finally:os.environ.clear();os.environ.update(old)
    engine=create_engine(config['api']['DATABASE_URL'],hide_parameters=True)
    try:
        with Session(engine) as db:
            end=date.fromisoformat(clock_metadata(db,s)['operational_date']);start=end-timedelta(days=7)
            ids={r['original_event_id'] for r in resolve_metrics(db,s.user_id,start,end) if r['is_current'] and r['measurement_source']=='apple_health'}
            events=list(db.scalars(select(Event).where(Event.event_id.in_(ids),Event.user_id==s.user_id,Event.source=='healthysync')))
            counts={t:0 for t in (('obsidian',) if date_labels else ('dashboard','sheets','obsidian'))}
            for event in events:
                for target in counts:
                    key=f'health-date-labels:{event.event_id}' if date_labels else f'event:{event.event_id}:{target}'
                    if db.scalar(select(ProjectionOutbox.job_id).where(ProjectionOutbox.user_id==s.user_id,ProjectionOutbox.dedupe_key==key)) is not None:continue
                    counts[target]+=1
                    if apply:queue_projection(db,event_id=event.event_id,user_id=s.user_id,target=target,job_type='health_date_labels' if date_labels else 'event_projection',payload={'event_id':event.event_id},dedupe_key=key)
            if apply:db.commit()
            else:db.rollback()
            return {'applied':apply,'window':[str(start),str(end)],'current_source_events':len(events),'missing_projections':counts,'existing_jobs_modified':0}
    finally:engine.dispose()

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--manifest',required=True,type=Path);p.add_argument('--apply',action='store_true');p.add_argument('--date-labels',action='store_true');a=p.parse_args()
    try:print(json.dumps(repair(a.manifest,a.apply,a.date_labels)))
    except Exception as e:print(json.dumps({'error':type(e).__name__}));sys.exit(1)
