"""Effective-dated day policy. Legacy dates are never recomputed in place."""
from datetime import datetime, date, time, timedelta, timezone
from zoneinfo import ZoneInfo
from .operational_time import ensure_aware, operational_date_for


def activation(settings):
    value=getattr(settings,'calendar_day_effective_at',None)
    return ensure_aware(value).astimezone(timezone.utc) if value else None


def version_at(at,settings):
    boundary=activation(settings)
    return 2 if boundary and ensure_aware(at)>=boundary else 1


def cutoff_at(at,settings):
    return 0 if version_at(at,settings)==2 else settings.operational_day_cutoff_hour


def policy_date_for(at,timezone_name,settings):
    return operational_date_for(at,timezone_name,cutoff_at(at,settings))


def day_bounds(day,timezone_name,settings):
    zone=ZoneInfo(timezone_name);boundary=activation(settings)
    midnight=datetime.combine(day,time(),zone).astimezone(timezone.utc)
    if boundary and midnight>=boundary:
        return midnight,datetime.combine(day+timedelta(days=1),time(),zone).astimezone(timezone.utc)
    start=datetime.combine(day,time(settings.operational_day_cutoff_hour),zone).astimezone(timezone.utc)
    end=datetime.combine(day+timedelta(days=1),time(settings.operational_day_cutoff_hour),zone).astimezone(timezone.utc)
    if boundary and start<boundary<end:end=boundary
    return start,end


def closed_window(reference,kind):
    """Inclusive date labels for exclusive [Sunday,Sunday), month or year."""
    if kind=='weekly':
        end=reference-timedelta(days=(reference.weekday()+1)%7)
        return end-timedelta(days=7),end
    if kind=='monthly':
        end=reference.replace(day=1)
        return (end-timedelta(days=1)).replace(day=1),end
    if kind=='annual':
        return date(reference.year-1,1,1),date(reference.year,1,1)
    raise ValueError('Unsupported period')


def rollout_preview(settings,now):
    zone=ZoneInfo(settings.reporting_timezone)
    local=ensure_aware(now).astimezone(zone)
    proposed=datetime.combine(local.date()+timedelta(days=1),time(),zone)
    return {'version':2,'effective_at':proposed.astimezone(timezone.utc).isoformat(),
        'reporting_timezone':settings.reporting_timezone,'day_start':'00:00',
        'weekly_window':'[Sunday 00:00, following Sunday 00:00)',
        'publication_hour':settings.report_publication_hour,'historical_rewrite':False,'activated':False}
