"""Read-only owner receipts: queued, provider saved, and device ACK are distinct."""
import base64
from sqlalchemy import select
from ..models import ProjectionOutbox,Event,CalendarLink
from ..vault_models import VaultDevice,VaultDocument,CloudVault


def delivery_receipt(session,settings,identity):
    job=session.get(ProjectionOutbox,identity)
    owner=job.user_id if job else None
    if job and not owner and job.event_id:
        event=session.get(Event,job.event_id);owner=event.user_id if event else None
    if not job or owner!=settings.user_id:raise ValueError('Delivery receipt unavailable')
    status='delivery_uncertain' if job.last_error=='delivery_unknown' else job.status
    result={'job_id':job.job_id,'target':job.target,'state':status,'event_id':job.event_id,
        'error_category':job.last_error,'documents':[],'calendar_url':None}
    if job.target=='calendar' and job.status=='completed':
        link=session.scalar(select(CalendarLink).where(CalendarLink.commitment_id==job.payload.get('commitment_id')))
        if link:
            eid=base64.urlsafe_b64encode(f'{link.google_event_id} {link.calendar_id}'.encode()).decode().rstrip('=')
            result['calendar_url']='https://calendar.google.com/calendar/event?eid='+eid
    for item in job.payload.get('delivery_documents',[]):
        doc=session.get(VaultDocument,item['document_id']);vault=session.get(CloudVault,doc.vault_id) if doc else None
        if not vault or vault.user_id!=settings.user_id:continue
        cursor=item.get('cursor') or (doc.change_sequence if doc.revision==item['revision'] else None)
        devices=list(session.scalars(select(VaultDevice).where(VaultDevice.vault_id==vault.vault_id,VaultDevice.revoked_at.is_(None))))
        result['documents'].append({'document_id':doc.document_id,'revision':item['revision'],
            'online_state':'saved_online','devices':[{'device_id':d.device_id,'label':d.label,
                'state':'download_acknowledged' if cursor is not None and d.acknowledged_cursor>=cursor else 'download_not_acknowledged'} for d in devices]})
    return result
