"""Versioned exclusive report windows, with explicit partial transition periods."""
from datetime import datetime,time,timedelta,timezone,date
from zoneinfo import ZoneInfo
from sqlalchemy import select
from ..models import ReportPeriod
from ..time_policy import activation,closed_window
from ..operational_time import ensure_aware


def bounds(report):
    meta=report.policy_meta or {}
    zone=ZoneInfo(report.operational_timezone)
    return (datetime.fromisoformat(meta['start_at']) if meta.get('start_at') else datetime.combine(report.period_start,time(report.cutoff_hour),zone).astimezone(timezone.utc),
            datetime.fromisoformat(meta['end_at']) if meta.get('end_at') else datetime.combine(report.period_end+timedelta(days=1),time(report.cutoff_hour),zone).astimezone(timezone.utc))


def publication_at(report):
    value=(report.policy_meta or {}).get('publication_at')
    return datetime.fromisoformat(value) if value else None


def _create(session,settings,kind,start,end,version,*,partial=False):
    zone=ZoneInfo(settings.reporting_timezone)
    first=start.astimezone(zone).date();last=(end-timedelta(microseconds=1)).astimezone(zone).date()
    category=kind+'_partial' if partial else kind
    existing=session.scalar(select(ReportPeriod).where(ReportPeriod.user_id==settings.user_id,
        ReportPeriod.period_type==category,ReportPeriod.period_start==first,ReportPeriod.period_end==last))
    if existing:return existing
    publish=datetime.combine(end.astimezone(zone).date(),time(settings.report_publication_hour),zone).astimezone(timezone.utc)
    if publish<end:publish+=timedelta(days=1)
    row=ReportPeriod(user_id=settings.user_id,period_type=category,period_start=first,period_end=last,
        operational_timezone=settings.reporting_timezone,cutoff_hour=0 if version==2 else settings.operational_day_cutoff_hour,
        event_watermark_utc=publish,state='collecting',local_context_status='missing',
        enrichment_deadline=publish+timedelta(days=7),policy_meta={'version':version,'period_kind':kind,
            'partial':partial,'start_at':start.isoformat(),'end_at':end.isoformat(),'publication_at':publish.isoformat(),
            'recording_watermark':publish.isoformat()})
    session.add(row);session.flush();return row


def transition_periods(session,settings):
    cut=activation(settings)
    if not cut:return []
    zone=ZoneInfo(settings.reporting_timezone);local=cut.astimezone(zone)
    result=[]
    for kind in ('weekly','monthly','annual'):
        rows=list(session.scalars(select(ReportPeriod).where(ReportPeriod.user_id==settings.user_id,
            ReportPeriod.period_type==kind)))
        published=[r for r in rows if r.published_at]
        if any(bounds(r)[0]<cut<bounds(r)[1] for r in published):
            raise ValueError('Activation overlaps a published report; choose a later rollout boundary')
        candidates=[bounds(r)[1] for r in published if bounds(r)[1]<=cut]
        if candidates:start=max(candidates)
        elif kind=='weekly':start=datetime.combine(local.date()-timedelta(days=(local.weekday()-5)%7),time(settings.operational_day_cutoff_hour),zone).astimezone(timezone.utc)
        elif kind=='monthly':start=datetime.combine(local.date().replace(day=1),time(settings.operational_day_cutoff_hour),zone).astimezone(timezone.utc)
        else:start=datetime(local.year,1,1,settings.operational_day_cutoff_hour,tzinfo=zone).astimezone(timezone.utc)
        if start>=cut:continue
        for row in rows:
            a,b=bounds(row)
            if not row.published_at and a<cut and b>start:row.state='superseded'
        result.append(_create(session,settings,kind,start,cut,1,partial=True))
    return result


def ensure_period(session,settings,kind,now):
    zone=ZoneInfo(settings.reporting_timezone);cut=activation(settings)
    start,end=closed_window(now.astimezone(zone).date(),kind)
    if datetime.combine(end,time(),zone).astimezone(timezone.utc)<=cut:
        day=cut.astimezone(zone).date()
        if kind=='weekly':end=day+timedelta(days=7-(day.weekday()+1)%7)
        elif kind=='monthly':end=date(day.year+(day.month==12),day.month%12+1,1)
        else:end=date(day.year+1,1,1)
        start=day
    a=max(datetime.combine(start,time(),zone).astimezone(timezone.utc),cut)
    b=datetime.combine(end,time(),zone).astimezone(timezone.utc)
    natural_start=closed_window(end,kind)[0]
    partial=a!=datetime.combine(natural_start,time(),zone).astimezone(timezone.utc)
    return _create(session,settings,kind,a,b,2,partial=partial)
