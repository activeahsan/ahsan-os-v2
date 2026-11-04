"""Cloud rendering has no filesystem dependency and no plaintext temp files."""
import hashlib
import json
import re
from datetime import datetime
from sqlalchemy import select, or_, and_
from ..crypto import unseal
from ..models import Event, EncryptedEnvelope, ProjectionOutbox, Metric, utc_now
from ..vault_models import VaultDocument, VaultMaterialization, VaultRevision
from ..obsidian import (merge_generated_section, event_sections, envelope_section,
    _frontmatter_and_body, _private_note_allowed)
from .cloud_vault import (owner_vault, lock_vault, path_digest, Mutation, mutate,
    read_document, VaultError)
from .private_memory import upsert_private_document, private_memory_available


class CloudNoteStorage:
    def __init__(self, session, settings):
        self.session, self.settings = session, settings
        self.vault = owner_vault(session, settings.user_id, settings)

    def generated_section(self, path, marker, content, operation_id):
        # Keep the vault lock while reading, merging and writing. A device edit
        # cannot race the read and have its ordinary prose overwritten.
        lock_vault(self.session, self.vault.vault_id)
        document = self.session.scalar(select(VaultDocument).where(VaultDocument.vault_id == self.vault.vault_id,
            VaultDocument.path_hmac == path_digest(path, self.settings)))
        if document and document.archived:
            raise VaultError('generated_target_archived')
        existing = read_document(self.session,self.vault.vault_id,document.document_id,self.settings)['content'] if document else '# ' + path.rsplit('/',1)[-1][:-3] + '\n'
        merged = merge_generated_section(existing, marker, content)
        if document and merged == existing:
            return {'document_id': document.document_id, 'revision': document.revision, 'status':'synced'}
        request = Mutation(operation_id=operation_id,kind='update' if document else 'create',
            document_id=document.document_id if document else None,base_revision=document.revision if document else 0,
            path=None if document else path,content=merged)
        return mutate(self.session,self.vault.vault_id,'cloud-worker',request,self.settings,source='cloud_generated')


def materialize(session, settings, source_key, sections):
    storage = CloudNoteStorage(session,settings)
    key = settings.user_id + ':' + source_key
    existing = session.scalar(select(VaultMaterialization).where(VaultMaterialization.source_key == key))
    if existing:
        return existing.result
    receipts = []
    for index,(path,marker,content) in enumerate(sections):
        operation_id = hashlib.sha256(f'{key}:{index}'.encode()).hexdigest()
        receipts.append(storage.generated_section(path,marker,content,operation_id))
    result = {'status':'saved_online','documents':receipts}
    session.add(VaultMaterialization(vault_id=storage.vault.vault_id,source_key=key,result=result))
    session.flush()
    return result


def materialize_job(session,settings,job):
    if not settings.cloud_vault_materialization_enabled:
        raise VaultError('cloud_materialization_disabled',503)
    if getattr(job,'job_type',None)=='report_mirror':
        from ..models import ReportPeriod, ReportRevision
        from .coaching_reports import mirror_report
        report=session.get(ReportPeriod,job.payload['report_id'])
        revision=session.get(ReportRevision,job.payload['revision_id'])
        if not report or not revision or job.user_id!=settings.user_id:raise VaultError('delivery_owner_mismatch')
        return mirror_report(session,settings,report,revision)
    if getattr(job,'job_type',None)=='context_statement':
        import base64,html
        from .conversation_history import decrypt_history
        from ..privacy import deterministic_privacy
        event=session.get(Event,job.event_id)
        if not event or event.user_id!=settings.user_id:raise VaultError('delivery_owner_mismatch')
        text=decrypt_history(base64.b64decode(event.payload['text_ciphertext']),settings).decode()
        if deterministic_privacy(text).value=='local_only':raise VaultError('context_restricted')
        day=event.payload['context_date']
        content='## Self-reported context — '+day+'\n\n'+html.escape(text)+'\n\nNot a proven causal explanation. Source: '+event.event_id
        return materialize(session,settings,'context:'+event.event_id,[('07 Insights/Context Journal/'+day+'.md','context-'+event.event_id,content)])
    if getattr(job,'job_type',None)=='cloud_writer_handoff':
        if job.user_id!=settings.user_id:
            raise VaultError('delivery_owner_mismatch')
        verified_at=datetime.fromisoformat(job.payload['verified_at']).isoformat()
        return materialize(session,settings,'writer-handoff:'+job.job_id,[
            ('90 System/Cloud Writer Handoff.md','writer-handoff-'+job.job_id,
             '# Cloud writer handoff\n\n'
             + 'Handoff requested at '+verified_at+'.\n'
             + 'This system record was saved by the cloud worker, not the Windows materializer.\n'
             + 'Online storage and device download are separate receipts.\n'
             + 'This is an operational record, not a personal activity, achievement, or coaching observation.')])
    if getattr(job,'job_type',None)=='conflict_note':
        return materialize(session,settings,'conflict:'+job.job_id,[(f'90 System/Conflicts/Core-{job.job_id}.md',
            'core-conflict-'+job.job_id,'# Structured write-back conflict\n\n'+json.dumps(job.payload,ensure_ascii=False,indent=2))])
    envelope_id = (job.payload or {}).get('envelope_id')
    if envelope_id:
        envelope = session.get(EncryptedEnvelope,envelope_id)
        if envelope is None:
            # Receipt existence proves prior delivery; missing ciphertext alone does not.
            key = settings.user_id + ':envelope:' + envelope_id
            receipt = session.scalar(select(VaultMaterialization).where(VaultMaterialization.source_key == key))
            if receipt: return receipt.result
            raise VaultError('envelope_missing',404)
        if envelope.user_id != settings.user_id or envelope.recipient_type != 'cloud' or envelope.key_id != settings.cloud_vault_key_id:
            raise VaultError('envelope_recipient_mismatch')
        plaintext = unseal(envelope.ciphertext,settings.cloud_vault_private_key)
        if hashlib.sha256(plaintext).hexdigest() != envelope.checksum:
            raise VaultError('envelope_integrity_failure')
        result = materialize(session,settings,'envelope:'+envelope.envelope_id,
            [envelope_section({'envelope_id':envelope.envelope_id,'source':envelope.source,
                'source_event_id':envelope.source_event_id,'privacy_class':envelope.privacy_class},plaintext)])
        # Confirmed user text is not an AI-generated article. Keep its private
        # recall copy separately rather than indexing generated note markers.
        if envelope.source=='telegram_obsidian_write' and private_memory_available(settings):
            write=json.loads(plaintext).get('obsidian_write',{})
            if write.get('text'):
                upsert_private_document(session,settings,document_id='confirmed-save:'+str(write['action_id']),
                    source='telegram',source_event_id=envelope.source_event_id,content=write['text'],revision=1,
                    document_type='telegram_memory',occurred_at=write.get('occurred_at') or envelope.received_at)
        session.delete(envelope)
        return result
    event = session.get(Event,job.event_id) if job.event_id else None
    if event is None or event.user_id != settings.user_id:
        raise VaultError('event_missing',404)
    metrics = session.scalars(select(Metric).where(Metric.event_id == event.event_id))
    payload = dict(event.payload or {})
    payload['metrics'] = [{'name':m.metric_name,'value':float(m.value_number) if m.value_number is not None else m.value_text,'unit':m.unit,'measurement_date':m.operational_date.isoformat()} for m in metrics]
    source_key='event:'+event.event_id
    if job.job_type=='health_date_labels':
        if event.source!='healthysync':raise VaultError('delivery_owner_mismatch')
        source_key='health-date-labels:'+event.event_id
    return materialize(session,settings,source_key,event_sections({
        'event_id':event.event_id,'event_type':event.event_type,'operational_date':event.operational_date.isoformat(),
        'source':event.source,'payload':payload,'confidence':float(event.confidence)}))


def process_cloud_envelope(session,settings):
    """Sensitive messages without a projection job, already interpreted by API."""
    if not settings.cloud_vault_materialization_enabled:
        return False
    already_queued=select(ProjectionOutbox.payload['envelope_id'].as_string()).where(
        ProjectionOutbox.target=='obsidian',ProjectionOutbox.payload['envelope_id'].as_string().is_not(None))
    envelope = session.scalar(select(EncryptedEnvelope).where(EncryptedEnvelope.user_id == settings.user_id,
        EncryptedEnvelope.recipient_type == 'cloud',
        EncryptedEnvelope.envelope_id.not_in(already_queued),
        or_(EncryptedEnvelope.status == 'awaiting_windows_reply_delivered',
            and_(EncryptedEnvelope.status == 'awaiting_windows',
                EncryptedEnvelope.source.not_in(['telegram','telegram_obsidian_write'])))).order_by(EncryptedEnvelope.received_at)
        .with_for_update(skip_locked=True).limit(1))
    if envelope is None: return False
    from .event_store import queue_projection
    queue_projection(session,event_id=None,user_id=settings.user_id,target='obsidian',job_type='cloud_envelope',
        payload={'envelope_id':envelope.envelope_id},dedupe_key='cloud-envelope:'+envelope.envelope_id)
    return True


def index_cloud_document(session,settings,document):
    """Only user-authored bodies enter recall. Never assert old provenance from dates."""
    if not private_memory_available(settings): return
    from ..models import PrivateMemoryDocument
    memory_id = 'cloud-vault:' + document.document_id
    existing = session.scalar(select(PrivateMemoryDocument).where(PrivateMemoryDocument.user_id == settings.user_id,
        PrivateMemoryDocument.document_id == memory_id))
    data = read_document(session,document.vault_id,document.document_id,settings)
    if data['source'] == 'cloud_generated' and not session.scalar(select(VaultRevision.revision_id).where(
        VaultRevision.document_id == document.document_id,VaultRevision.source.in_(['device','migration'])).limit(1)):
        if existing: existing.deleted_at=utc_now()
        return
    metadata,body = _frontmatter_and_body(data['content'])
    allowed = not document.archived and _private_note_allowed(data['path'],metadata)
    body = re.sub(r'<!-- AHSAN_OS:START .*?-->.*?<!-- AHSAN_OS:END .*?-->','',body,flags=re.DOTALL).strip()
    if not allowed or not body or len(body)>120_000:
        if existing: existing.deleted_at=utc_now()
        return
    # Journal dates are searchable claims, not proof of authorship time. Closed
    # reports still use only server-received provenance below.
    note_date=data['server_received_at']
    claimed=metadata.get('occurred_at')
    if not claimed:
        match=re.search(r'(\d{4}-\d{2}-\d{2})',data['path'])
        claimed=match.group(1)+'T12:00:00+00:00' if match else None
    if claimed:
        try:note_date=datetime.fromisoformat(str(claimed).replace('Z','+00:00')).isoformat()
        except (ValueError,TypeError):pass
    upsert_private_document(session,settings,document_id=memory_id,source='obsidian',content=body,
        revision=document.revision,source_path_hash=document.path_hmac,document_type='journal' if data['path'].startswith('04 Daily/') else 'note',
        occurred_at=note_date,source_created_at=data['server_received_at'])
    # Device dates do not backdate context. Migration/imported and generated
    # revisions are never evidence of newly authored personal context.
    if data['source']=='device' and (data['path'].startswith(('04 Daily/','06 Reviews/')) or metadata.get('coaching_scope')=='include'):
        from ..obsidian import COACHING_PATTERNS
        from ..schemas import ContextObservationIn
        from .behavioral import record_context_observation
        evidence_hash=hashlib.sha256(body.encode()).hexdigest()
        for factor,patterns in COACHING_PATTERNS.items():
            if any(re.search(pattern,body,re.I) for pattern in patterns):
                record_context_observation(session,ContextObservationIn(factor_key=factor,intensity='unknown',
                    occurred_at=data['server_received_at'],source_created_at=data['server_received_at'],
                    source='obsidian',source_reference=f'cloud-vault:{document.document_id}:{document.revision}:{factor}',
                    evidence_hash=evidence_hash,confidence=0.5),settings)
