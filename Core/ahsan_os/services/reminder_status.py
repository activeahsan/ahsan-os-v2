"""Bounded read-only reminder evidence, separate from connection health."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo
from sqlalchemy import select
from ..models import JobRun, ProjectionOutbox, Profile
from ..operational_time import ensure_aware


def reminder_status(session,settings,start,end):
    from .routine import routine_preferences
    from .permissions import policy,require
    require(session,settings,'read_records')
    routine=routine_preferences(session,settings)
    zone=ZoneInfo(settings.operational_timezone)
    # Actual occurrence time, not a commitment's schedule, determines this range.
    a=datetime.combine(start,time(),zone);b=datetime.combine(end+timedelta(days=1),time(),zone)
    rows=list(session.scalars(select(JobRun).where(JobRun.job_name=='scheduled_occurrence',
        JobRun.detail['owner'].as_string()==settings.user_id).order_by(JobRun.started_at.desc()).limit(500)))
    decisions=[]
    for row in rows:
        detail=row.detail
        try:due=ensure_aware(datetime.fromisoformat(detail['due_at']))
        except (KeyError,ValueError,TypeError):continue
        if not a<=due<b:continue
        job=session.get(ProjectionOutbox,detail.get('delivery_job_id')) if detail.get('delivery_job_id') else None
        valid=job and job.user_id==settings.user_id and job.target=='telegram'
        decisions.append({'id':row.run_id,'kind':detail.get('kind'),'due_at':detail['due_at'],
            'status':row.status,'reason':detail.get('reason'),'expires_at':detail.get('expires_at'),
            'delivery_status':job.status if valid else None,'attempts':job.attempts if valid else 0,
            'provider_receipt_observed':bool(valid and job.status=='completed' and job.payload.get('message_ids'))})
    return {'routine_outreach_allowed':policy(session,settings).routine_outreach,
        'morning':routine['morning'],'evening':routine['evening'],
        'quiet_start':routine['quiet_start'],'quiet_end':routine['quiet_end'],
        'decisions':decisions[:40],'truncated':len(decisions)>40 or len(rows)==500,
        'basis':'scheduler_and_delivery_records_not_commitment_times',
        'coverage':'No matching decision means unverified scheduling, not proof that a reminder was delivered.'}
