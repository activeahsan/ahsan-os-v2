"""Reversible record lifecycle, expressed as immutable canonical events."""
from sqlalchemy import select
from ..models import Event

def lifecycle_states(session,user_id,watermark=None):
    query=select(Event).where(Event.user_id==user_id,Event.event_type.in_(['privacy.archive','privacy.restore']))
    if watermark:query=query.where(Event.created_at<=watermark)
    result={}
    for row in session.scalars(query.order_by(Event.created_at,Event.event_id)):
        target=row.payload.get('target_event_id')
        if isinstance(target,str):result[target]={'archived':row.event_type=='privacy.archive',
            'revision':int(row.payload.get('lifecycle_revision',1)),'receipt_id':row.event_id}
    return result

def archived_ids(session,user_id,watermark=None):
    ids={key for key,value in lifecycle_states(session,user_id,watermark).items() if value['archived']}
    query=select(Event.event_id,Event.supersedes_event_id).where(Event.user_id==user_id,Event.supersedes_event_id.is_not(None))
    if watermark:query=query.where(Event.created_at<=watermark)
    chains=list(session.execute(query))
    for _ in range(len(chains)):
        extra={child for child,parent in chains if parent in ids}-ids
        if not extra:break
        ids|=extra
    return ids
