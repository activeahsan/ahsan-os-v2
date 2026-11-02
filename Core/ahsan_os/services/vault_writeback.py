"""Marked-note validation shared with Windows; narratives stay in encrypted revisions."""
import hashlib
import re
from datetime import datetime
from sqlalchemy import select
from ..models import Event, Profile
from ..operational_time import active_timezone
from ..obsidian import parse_marked_text, _frontmatter_and_body, _private_note_allowed
from ..schemas import EventCreate, PrivacyClass
from .cloud_vault import read_document, canonical, VaultError
from .event_store import create_event, queue_projection

ENUMS={
    'status':{'planned','active','paused','completed','cancelled','tentative','weakened','refuted'},
    'priority':{'low','medium','high'},
    'decision':{'keep','adjust','pause','stop'},
}


def structured_writeback(session,settings,document):
    data=read_document(session,document.vault_id,document.document_id,settings)
    if document.archived or data['source']!='device':return
    metadata,_=_frontmatter_and_body(data['content'])
    if metadata.get('generated') or metadata.get('imported'):return
    if any(x in str(metadata.get('origin',metadata.get('source',''))).lower() for x in ('import','clip','web','external','generated')):return
    if data['path'].startswith(('90 System/','05 Evidence/')):return
    record=parse_marked_text(data['content'],data['path'])
    if record is None:return
    identity=hashlib.sha256(record['record_id'].encode()).hexdigest()
    fields=record['payload']['fields'];safe={}
    # No free-form title, body, name, private path or unrecognized value is ever
    # copied into a normal ledger field. All originals remain recoverable.
    for name,value in fields.items():
        if name in ENUMS and isinstance(value,str) and value in ENUMS[name]:safe[name]=value
        elif name=='confidence' and type(value) in (int,float) and 0<=value<=1:safe[name]=value
        elif name=='target_count' and type(value) in (int,float) and 0<=value<=1_000_000:safe[name]=value
        elif name in ('commitment_id','evidence_event_id','target_event_id') and isinstance(value,str) and re.fullmatch(r'[a-f0-9-]{36}',value):safe[name]=value
    fingerprint=hashlib.sha256(canonical(record['payload'])).hexdigest()
    previous=session.scalar(select(Event).where(Event.user_id==settings.user_id,Event.source=='cloud_vault_writeback',
        Event.source_event_id.startswith(identity+':r')).order_by(Event.created_at.desc()).limit(1))
    if previous and int(previous.payload.get('revision',0))>=record['revision']:
        if previous.payload.get('revision')==record['revision'] and previous.payload.get('input_hash')==fingerprint:return
        queue_projection(session,event_id=None,user_id=settings.user_id,target='obsidian',job_type='conflict_note',
            payload={'record_id_hash':identity,'local_revision':record['revision'],'core_revision':previous.payload.get('revision'),
                'reason':'Marked revision changed; preserve versions and increment revision after review.'},
            dedupe_key='marked-conflict:'+identity+':'+fingerprint)
        return
    occurred=datetime.fromisoformat(data['server_received_at'])
    profile=session.get(Profile,settings.user_id)
    timezone_name=active_timezone(profile.operational_timezone if profile else settings.operational_timezone,
        profile.travel_timezone if profile else None,profile.travel_until if profile else None,occurred)
    event,_=create_event(session,EventCreate(source='cloud_vault_writeback',source_event_id=identity+':r'+str(record['revision']),
        event_type='obsidian.'+record['record_type'],occurred_at_utc=datetime.fromisoformat(data['server_received_at']),
        source_timezone=timezone_name,operational_timezone=timezone_name,
        privacy_class=PrivacyClass.NON_SENSITIVE,payload={'safe_summary':'Marked structured note updated.',
            'record_type':record['record_type'],'record_id_hash':identity,'revision':record['revision'],
            'vault_document_id':document.document_id,'document_revision':document.revision,'input_hash':fingerprint,
            'fields':safe,'withheld_field_count':len(fields)-len(safe),
            'requires_confirmation':record['record_type'] in ('correction','commitment_status'),
            'narrative_retained_encrypted':True},supersedes_event_id=previous.event_id if previous else None),settings)
    queue_projection(session,event_id=event.event_id,target='dashboard',job_type='obsidian_writeback',
        payload={'event_id':event.event_id},dedupe_key='cloud-writeback:'+event.event_id)
