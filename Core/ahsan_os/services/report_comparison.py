"""Comparisons are frozen with a revision; never query live data on page visits."""
from datetime import timedelta
from sqlalchemy import select
from ..models import ReportPeriod,ReportRevision

TOTALS={'steps','lecture_parts','focused_minutes','practice_minutes','workout_minutes','questions_solved','recovery_minutes'}


def freeze_comparison(session,report,current):
    meta=report.policy_meta or {}
    if meta.get('partial'):return {'status':'unavailable','reason':'partial_transition_period','rows':[]}
    prior=session.scalar(select(ReportPeriod).where(ReportPeriod.user_id==report.user_id,
        ReportPeriod.period_type==report.period_type,ReportPeriod.period_end==report.period_start-timedelta(days=1),
        ReportPeriod.published_at.is_not(None)))
    if not prior or prior.cutoff_hour!=report.cutoff_hour or prior.operational_timezone!=report.operational_timezone or (prior.policy_meta or {}).get('partial'):
        return {'status':'unavailable','reason':'no_adjacent_compatible_published_period','rows':[]}
    if report.period_end-report.period_start != prior.period_end-prior.period_start:
        return {'status':'unavailable','reason':'unequal_period_lengths','rows':[]}
    revision=session.scalar(select(ReportRevision).where(ReportRevision.report_id==prior.report_id).order_by(ReportRevision.revision_number.desc()).limit(1))
    if not revision:return {'status':'unavailable','reason':'previous_revision_missing','rows':[]}
    rows=[]
    for key,value in current['metrics'].items():
        old=revision.content.get('metrics',{}).get(key)
        if not old or old.get('sources')!=value.get('sources'):continue
        name=key.split('|')[0];aggregate='total' if name in TOTALS else 'average'
        a=value.get(aggregate);b=old.get(aggregate)
        if not isinstance(a,(int,float)) or not isinstance(b,(int,float)):continue
        change=a-b
        rows.append({'metric':name,'key':key,'unit':key.split('|')[2],'aggregation':aggregate,
            'current':a,'previous':b,'change':round(change,2),
            'percent_change':round(change/abs(b)*100,1) if b else None,
            'percent_note':None if b else 'No previous recorded value for a percentage comparison.',
            'direction':'increase' if change>0 else 'decrease' if change<0 else 'unchanged',
            'current_observed_days':value.get('coverage_days',0),'previous_observed_days':old.get('coverage_days',0),
            'current_per_observed_day':round(value['total']/value['coverage_days'],2) if name in TOTALS and value.get('coverage_days') else None,
            'previous_per_observed_day':round(old['total']/old['coverage_days'],2) if name in TOTALS and old.get('coverage_days') else None})
    return {'status':'available' if rows else 'unavailable','reason':None if rows else 'no_compatible_measurements',
        'previous_report_id':prior.report_id,
        'previous_revision_id':revision.revision_id,'previous_input_hash':revision.input_hash,
        'previous_start':prior.period_start.isoformat(),'previous_end':prior.period_end.isoformat(),'rows':rows}
