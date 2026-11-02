"""Resolve short ratings only against durable, owner-bound delivered prompts."""
import re
from datetime import date
from sqlalchemy import select
from ..models import ProjectionOutbox
from ..schemas import DailyPulseIn


def pulse_from_reply(session, settings, message, text, source_id, occurred, timezone_name, labelled):
    reply_id=(message.get('reply_to_message') or {}).get('message_id')
    if not reply_id:return labelled,None
    jobs=session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,
        ProjectionOutbox.target=='telegram', ProjectionOutbox.status=='completed')
        .order_by(ProjectionOutbox.created_at.desc()).limit(1000))
    prompt=next((row for row in jobs if reply_id in row.payload.get('message_ids',[])),None)
    fields=prompt.payload.get('pulse_fields',[]) if prompt else []
    numeric=bool(re.fullmatch(r'\s*(?:10|[0-9])(?:[\s,/]+(?:10|[0-9])){0,2}\s*[.!]?\s*',text))
    if not fields:
        if numeric:return None,'Which rating and date is that for? No rating was saved.'
        return labelled,None
    if labelled is None and not numeric:return None,None
    from .telegram_facts import _actual_date
    explicit_date=_actual_date(text,timezone_name)
    intended=date.fromisoformat(explicit_date or prompt.payload['pulse_date'])
    if labelled is None:
        numbers=[int(value) for value in re.findall(r'\d+',text)]
        if len(numbers)!=len(fields):
            return None,'Please specify '+', '.join(fields)+' separately (0–10), or name the rating. Nothing was saved.'
        labelled=DailyPulseIn(source_event_id=source_id,occurred_at=occurred,source_timezone=timezone_name,
            **dict(zip(fields,numbers)))
    # Explicit labels may update a subset. Current day revisions are checked by
    # the shared service; missing fields never clear prior answers.
    return labelled.model_copy(update={'intended_date':intended,'prompt_id':prompt.job_id}),None
