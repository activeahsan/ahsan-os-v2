"""Durable owner/version/date occurrences, including non-delivery decisions."""
import uuid
from datetime import timedelta
from ..models import JobRun
from ..operational_time import ensure_aware


def occurrence(session,settings,key,due,*,kind,timezone_name):
    identity=str(uuid.uuid5(uuid.NAMESPACE_URL,'ahsan-occurrence:'+key))
    row=session.get(JobRun,identity)
    if row is None:
        row=JobRun(run_id=identity,job_name='scheduled_occurrence',status='scheduled',
            detail={'owner':settings.user_id,'key':key,'kind':kind,'timezone':timezone_name,
                'due_at':due.isoformat(),'expires_at':(due+timedelta(hours=2)).isoformat(),'decision':'scheduled'})
        session.add(row);session.flush()
    return row


def decide(row,now,reason=None):
    if row.status in {'queued','processing','completed','suppressed','expired','failed','delivery_unknown'}:return False
    from datetime import datetime
    due=ensure_aware(datetime.fromisoformat(row.detail['due_at']))
    expiry=ensure_aware(datetime.fromisoformat(row.detail['expires_at']))
    if now<due:return False
    if now>=expiry:state='expired';reason='useful_window_elapsed'
    elif reason in {'rest_day','ratings_already_answered','permission_disabled','already_scheduled_under_previous_version'}:state='suppressed'
    elif reason:state='deferred'
    else:return True
    row.status=state;row.detail={**row.detail,'decision':state,'reason':reason,'decided_at':now.isoformat()}
    if state in {'expired','suppressed'}:row.finished_at=now
    return False


def diagnostics(session,settings,limit=40):
    from sqlalchemy import select
    rows=session.scalars(select(JobRun).where(JobRun.job_name=='scheduled_occurrence',
        JobRun.detail['owner'].as_string()==settings.user_id).order_by(JobRun.started_at.desc()).limit(limit))
    return [{'id':r.run_id,'status':r.status,**r.detail} for r in rows]


def delivery_decision(session,job,state,reason=None):
    from ..models import utc_now
    identity=job.payload.get('checkin_run_id')
    row=session.get(JobRun,identity) if identity else None
    if row:
        row.detail={**row.detail,'decision':state,'reason':reason,'delivery_job_id':job.job_id,'decided_at':utc_now().isoformat()}
        if state!='deferred':row.status=state
        if state in {'completed','expired','suppressed','failed','delivery_unknown'}:row.finished_at=utc_now()
