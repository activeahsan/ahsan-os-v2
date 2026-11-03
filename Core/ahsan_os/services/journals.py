"""Dated exact originals, separate approved summaries and revision-safe edits.

No model calls, migration, activity creation, automatic summary or XP. All content
and registry metadata use existing encrypted storage. Caller commits atomically.
"""
from datetime import date, datetime, time
from zoneinfo import ZoneInfo
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from ..models import CoachAction, utc_now
from ..vault_models import CloudVault, VaultDocument, VaultDevice
from ..privacy import private_journal_privacy
from .connector_errors import ConnectorError
from .cloud_vault import Mutation, mutate, owner_vault, read_document
from .event_store import canonical_hash
from .permissions import require


class Save(BaseModel):
    model_config = ConfigDict(extra='forbid')
    on: date
    text: str = Field(min_length=1, max_length=20000)
    approved_summary: str | None = Field(default=None, min_length=1, max_length=10000)
    source_message_id: str | None = Field(default=None, max_length=128)


class Edit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    journal_id: str = Field(min_length=1, max_length=36)
    component: str = Field(pattern=r'^(original|summary)$')
    expected_revision: int = Field(ge=1)
    find: str = Field(min_length=1, max_length=20000)
    replace: str = Field(max_length=20000)

class Summary(BaseModel):
    model_config = ConfigDict(extra='forbid')
    journal_id: str = Field(min_length=1,max_length=36)
    expected_original_revision: int = Field(ge=1,strict=True)
    approved_summary: str = Field(min_length=1,max_length=10000)

def validate_summary(session,settings,raw):
    require(session,settings,'note_changes')
    p=Summary.model_validate(raw)
    _,data=registry(session,settings,p.journal_id)
    original=read(session,settings,p.journal_id)
    if original['revision']!=p.expected_original_revision:raise ValueError('Journal revision changed')
    if 'summary' in data['documents']:raise ValueError('Summary already exists; use a revision-bound summary edit')
    _safe(p.approved_summary)
    return p.model_dump(mode='json')

def add_summary(session,settings,raw,source_id):
    from .owner_lock import lock_owner
    from .chatgpt_gateway import pack
    lock_owner(session,settings.user_id)
    key='journal-summary:'+source_id
    digest=canonical_hash(raw)
    prior=session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,CoachAction.idempotency_key==key))
    if prior:
        if prior.proposal['fingerprint']!=digest:raise ValueError('Summary submission ID reused')
        return prior.proposal['receipt']
    p=validate_summary(session,settings,raw)
    row,data=registry(session,settings,p['journal_id'])
    with session.begin_nested():
        vault=owner_vault(session,settings.user_id,settings)
        result=mutate(session,vault.vault_id,'core-journal',Mutation(
            operation_id=canonical_hash(key),kind='create',base_revision=0,
            path='07 Insights/Journals/'+data['on']+'/'+row.action_id+'-summary.md',
            content=p['approved_summary']),settings,source='owner_journal')
        data={**data,'documents':{**data['documents'],'summary':result['document_id']}}
        row.proposal={**row.proposal,'ciphertext':pack(data,settings)}
        session.flush()
        _index(session,settings,row.action_id,data['on'],'summary',result)
        if read(session,settings,row.action_id,'summary')['content']!=p['approved_summary']:raise ValueError('Summary readback mismatch')
        receipt={'type':'journal_summary_saved','journal_id':row.action_id,'state':'saved_online',
            'documents':[{**result,'component':'summary'}],'original_unchanged':True,
            'device_state':'download_not_verified','new_activities':0,'new_xp':0}
        session.add(CoachAction(user_id=settings.user_id,action_type='journal_summary',status='completed',
            idempotency_key=key,confirmed_at=utc_now(),proposal={'fingerprint':digest,'receipt':receipt}))
        session.flush()
    return receipt


class LegacyEdit(BaseModel):
    model_config=ConfigDict(extra='forbid')
    document_id:str=Field(min_length=1,max_length=36)
    expected_revision:int=Field(ge=1,strict=True)
    find:str=Field(min_length=1,max_length=20000)
    replace:str=Field(max_length=20000)


def _safe(text):
    if not text.strip() or private_journal_privacy(text).value == 'local_only':
        raise ConnectorError('journal_text_restricted','journal_validation')


def read_legacy(session,settings,identity,revision=None):
    require(session,settings,'read_records')
    if identity.startswith('confirmed-save:'):
        from .private_memory import read_confirmed_save
        value=read_confirmed_save(session,settings,identity,revision)
        _safe(value['content'])
        return value
    vault=session.scalar(select(CloudVault).where(CloudVault.user_id==settings.user_id))
    if not vault:raise ValueError('Owner vault unavailable')
    value=read_document(session,vault.vault_id,identity,settings,revision)
    if value['archived']:raise ValueError('Archived document')
    _safe(value['content'])
    return {**value,'state':'saved_online','scope':'owner_private_workspace',
        'notice':'Exact existing note; not migrated or reclassified as a dated journal.'}


def validate_legacy_edit(session,settings,raw):
    require(session,settings,'note_changes')
    p=LegacyEdit.model_validate(raw).model_dump()
    current=read_legacy(session,settings,p['document_id'])
    if current.get('edit_policy') in {'read_only','journal_confirmation'}:
        raise ValueError('Protected generated document or registered journal: use a separate reflection or the exact journal_edit workflow')
    if current['revision']!=p['expected_revision']:raise ValueError('Document revision changed; refresh preview')
    if current['content'].count(p['find'])!=1:raise ValueError('Choose one unique exact passage')
    _safe(current['content'].replace(p['find'],p['replace'],1))
    return p


def edit_legacy(session,settings,raw,source_id):
    from .owner_lock import lock_owner
    lock_owner(session,settings.user_id)
    p=validate_legacy_edit(session,settings,raw)
    current=read_legacy(session,settings,p['document_id'])
    vault=session.scalar(select(CloudVault).where(CloudVault.user_id==settings.user_id))
    expected=current['content'].replace(p['find'],p['replace'],1)
    result=mutate(session,vault.vault_id,'core-journal',Mutation(operation_id=canonical_hash(source_id),
        kind='update',document_id=p['document_id'],base_revision=p['expected_revision'],content=expected),settings,source='owner_journal')
    if result['status']=='conflict':raise ValueError('Document changed concurrently; refresh preview')
    if read_legacy(session,settings,p['document_id'])['content']!=expected:raise ValueError('Exact note readback failed')
    return {'type':'note_edited','state':'saved_online','documents':[result],
        'device_state':'download_not_verified','original_revision_preserved':True,'new_activities':0,'new_xp':0}


def registry(session, settings, identity):
    row = session.get(CoachAction, identity, populate_existing=True)
    if not row or row.user_id != settings.user_id or row.action_type != 'journal_record' or row.status != 'completed':
        raise ValueError('Journal unavailable')
    from .chatgpt_gateway import unpack
    return row, unpack(row.proposal['ciphertext'], settings)


def listing(session,settings,args):
    require(session,settings,'read_records')
    if set(args)-{'limit','before'}:raise ValueError('Invalid journal listing')
    limit=args.get('limit',20)
    if type(limit)!=int or not 1<=limit<=50:raise ValueError('Invalid limit')
    query=select(CoachAction).where(CoachAction.user_id==settings.user_id,CoachAction.action_type=='journal_record',CoachAction.status=='completed')
    if args.get('before'):
        anchor,_=registry(session,settings,args['before'])
        from sqlalchemy import or_,and_
        query=query.where(or_(CoachAction.created_at<anchor.created_at,and_(CoachAction.created_at==anchor.created_at,CoachAction.action_id<anchor.action_id)))
    rows=list(session.scalars(query.order_by(CoachAction.created_at.desc(),CoachAction.action_id.desc()).limit(limit+1)))
    from .chatgpt_gateway import unpack
    return {'journals':[{'journal_id':r.action_id,'on':unpack(r.proposal['ciphertext'],settings)['on'],
        'components':list(unpack(r.proposal['ciphertext'],settings)['documents']),'created_at':r.created_at.isoformat()} for r in rows[:limit]],
        'next_before':rows[limit-1].action_id if len(rows)>limit else None,
        'notice':'Registered dated journals only; legacy inbox entries remain in their original notes.'}


def read(session, settings, identity, component='original', revision=None):
    require(session, settings, 'read_records')
    if component not in {'original','summary'}:
        raise ValueError('Unknown journal component')
    row, data = registry(session, settings, identity)
    if component not in data['documents']:
        raise ValueError('This journal has no approved summary')
    vault = session.scalar(select(CloudVault).where(CloudVault.user_id == settings.user_id))
    if not vault:
        raise ValueError('Journal vault unavailable')
    value = read_document(session, vault.vault_id, data['documents'][component], settings, revision)
    if value['archived']:
        raise ValueError('Journal component archived')
    _safe(value['content'])  # Device edits must not bypass pre-retrieval disposition.
    document=session.get(VaultDocument,value['document_id'])
    cursor=document.change_sequence if document.revision==value['revision'] else None
    devices=list(session.scalars(select(VaultDevice).where(VaultDevice.vault_id==vault.vault_id,
        VaultDevice.revoked_at.is_(None))))
    return {**value, 'journal_id': row.action_id, 'journal_date': data['on'],
        'online_state':'saved_online', 'devices':[{'device_id':d.device_id,'label':d.label,
            'state':'download_acknowledged' if cursor is not None and d.acknowledged_cursor>=cursor else 'download_not_verified'} for d in devices],
        'component': component, 'source_message_id': data.get('source_message_id'),
        'scope': 'owner_private_workspace', 'interpretation': 'Exact original' if component == 'original' else 'Owner-approved summary, not original text'}


def validate_save(settings, raw):
    from .cloud_vault import require_enabled
    require_enabled(settings)
    value = Save.model_validate(raw)
    if value.on > utc_now().astimezone(ZoneInfo(settings.operational_timezone)).date():
        raise ValueError('A journal needs an actual date, not a future plan')
    _safe(value.text)
    if value.approved_summary is not None:
        _safe(value.approved_summary)
    return value.model_dump(mode='json', exclude_none=True)


def validate_edit(session, settings, raw):
    require(session, settings, 'note_changes')
    value = Edit.model_validate(raw)
    current = read(session, settings, value.journal_id, value.component)
    if current['revision'] != value.expected_revision:
        raise ValueError('Journal revision changed; refresh the exact edit preview')
    if current['content'].count(value.find) != 1:
        raise ValueError('Choose one unique exact passage; unrelated prose will not be replaced')
    _safe(current['content'].replace(value.find, value.replace, 1))
    return value.model_dump(mode='json')


def _index(session, settings, journal_id, on, component, result):
    from .private_memory import private_memory_available, upsert_private_document
    if private_memory_available(settings):
        value = read(session, settings, journal_id, component)
        upsert_private_document(session, settings, document_id='journal:'+journal_id+':'+component,
            source='journal', source_event_id=journal_id, content=value['content'], revision=result['revision'],
            document_type='journal_'+component,
            occurred_at=datetime.combine(date.fromisoformat(on), time(12), ZoneInfo(settings.operational_timezone)))


def save(session, settings, raw, source_id):
    require(session, settings, 'note_changes')
    from .owner_lock import lock_owner
    from .chatgpt_gateway import pack
    lock_owner(session, settings.user_id)
    p = validate_save(settings, raw)
    key = 'journal:'+source_id
    digest = canonical_hash(p)
    existing = session.scalar(select(CoachAction).where(CoachAction.user_id == settings.user_id, CoachAction.idempotency_key == key))
    if existing:
        if existing.proposal['fingerprint'] != digest:
            raise ValueError('Journal submission ID reused with different text')
        return existing.proposal['receipt']
    from .accountability import cutover,private_rows
    if cutover(settings,utc_now()):
        for candidate in private_rows(session,settings,'journal_record'):
            from .chatgpt_gateway import unpack
            old=unpack(candidate.proposal['ciphertext'],settings)
            if old['on']!=p['on']:continue
            original=read(session,settings,candidate.action_id)
            if original['content']!=p['text']:continue
            if p.get('approved_summary') and ('summary' not in old['documents'] or read(session,settings,candidate.action_id,'summary')['content']!=p['approved_summary']):raise ValueError('Original already saved; preview a separate revision-bound summary change')
            return {**candidate.proposal['receipt'],'state':'saved_online','duplicate':True,'message':'Identical dated original already saved online; existing identity retained. Device download is separate.'}
    with session.begin_nested():
        row = CoachAction(user_id=settings.user_id, action_type='journal_record', status='completed',
            idempotency_key=key, confirmed_at=utc_now(), proposal={})
        session.add(row); session.flush()
        vault = owner_vault(session, settings.user_id, settings)
        docs = {}; receipts = []
        for component, text in [('original',p['text']), ('summary',p.get('approved_summary'))]:
            if text is None:
                continue
            path = '07 Insights/Journals/'+p['on']+'/'+row.action_id+'-'+component+'.md'
            result = mutate(session, vault.vault_id, 'core-journal', Mutation(
                operation_id=canonical_hash({'source': source_id, 'component': component}),
                kind='create', base_revision=0, path=path, content=text), settings, source='owner_journal')
            docs[component] = result['document_id']; receipts.append({**result, 'component': component})
        row.proposal = {'fingerprint': digest, 'ciphertext': pack({'on': p['on'], 'documents': docs,
            'source_message_id': p.get('source_message_id')}, settings)}
        # Production disables autoflush. registry(populate_existing=True) must
        # see this payload before indexing/readback; flush is not a commit.
        session.flush()
        for item in receipts:
            _index(session, settings, row.action_id, p['on'], item['component'], item)
            actual = read(session, settings, row.action_id, item['component'])
            expected = p['text'] if item['component']=='original' else p['approved_summary']
            if actual['content'] != expected:
                raise ValueError('Journal readback mismatch')
        result = {'type': 'journal_saved', 'journal_id': row.action_id, 'state': 'saved_online',
            'documents': receipts, 'device_state': 'download_not_verified', 'new_activities': 0, 'new_xp': 0,
            'message': 'Exact original saved online; any approved summary is separate. Device download is not yet verified.'}
        row.proposal = {**row.proposal, 'receipt': result}; session.flush()
    return result


def edit(session, settings, raw, source_id):
    require(session, settings, 'note_changes')
    from .owner_lock import lock_owner
    lock_owner(session, settings.user_id)
    # Outer connector confirmations provide replay receipts before revalidation.
    p = validate_edit(session, settings, raw)
    current = read(session, settings, p['journal_id'], p['component'])
    vault = session.scalar(select(CloudVault).where(CloudVault.user_id == settings.user_id))
    with session.begin_nested():
        result = mutate(session, vault.vault_id, 'core-journal', Mutation(operation_id=canonical_hash(source_id),
            kind='update', document_id=current['document_id'], base_revision=p['expected_revision'],
            content=current['content'].replace(p['find'], p['replace'], 1)), settings, source='owner_journal')
        if result['status'] == 'conflict':
            raise ValueError('Journal changed concurrently; refresh preview')
        _index(session, settings, p['journal_id'], current['journal_date'], p['component'], result)
        actual = read(session, settings, p['journal_id'], p['component'])
        if actual['content'] != current['content'].replace(p['find'], p['replace'], 1):
            raise ValueError('Journal readback mismatch')
    return {'type': 'journal_edited', 'state': 'saved_online', 'journal_id': p['journal_id'],
        'documents': [{**result, 'component': p['component']}], 'device_state': 'download_not_verified',
        'original_revision_preserved': True, 'new_activities': 0, 'new_xp': 0}
