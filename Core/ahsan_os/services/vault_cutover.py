"""Owner-only, previewed preservation of missing generated blocks at cutover.

Never replaces user prose or an existing cloud marker. Local/cloud disagreements
remain in the encrypted backups; a prose disagreement stops rather than merges.
"""
import hashlib
import re

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from ..vault_models import VaultMaterialization
from .cloud_vault import (Mutation, VaultError, canonical, lock_vault, mutate,
                         owner_vault, read_document)

BLOCK = re.compile(r'<!-- AHSAN_OS:START ([A-Za-z0-9:_.-]{1,128}) -->.*?<!-- AHSAN_OS:END \1 -->', re.DOTALL)


class GeneratedMerge(BaseModel):
    model_config = ConfigDict(extra='forbid')
    operation_id: str = Field(min_length=8, max_length=128, pattern=r'^[A-Za-z0-9:_-]+$')
    document_id: str = Field(min_length=36, max_length=36)
    base_revision: int = Field(ge=1)
    local_content: str = Field(max_length=1_048_576)
    confirmed: bool = False


def blocks(content):
    found = list(BLOCK.finditer(content))
    if (content.count('<!-- AHSAN_OS:START ') != len(found)
            or content.count('<!-- AHSAN_OS:END ') != len(found)
            or len({m[1] for m in found}) != len(found)):
        raise VaultError('generated_markers_require_review')
    return {m[1]: m[0] for m in found}, BLOCK.sub('', content).strip()


def preserved_merge(local, remote):
    local_blocks, local_body = blocks(local)
    remote_blocks, remote_body = blocks(remote)
    if local_body != remote_body:
        raise VaultError('user_prose_differs_review_required')
    missing = [b for k, b in local_blocks.items() if k not in remote_blocks]
    # Existing remote bytes stay intact, including whitespace and newer blocks.
    merged = remote + ('\n\n' + '\n\n'.join(missing) + '\n' if missing else '')
    return merged, {'missing_blocks': len(missing),
        'differing_existing_blocks_preserved': sum(k in remote_blocks and b != remote_blocks[k]
                                                  for k, b in local_blocks.items())}


def reconcile_generated(session, settings, request):
    vault = owner_vault(session, settings.user_id, settings)
    lock_vault(session, vault.vault_id)
    source_key = settings.user_id + ':cutover-generated:' + request.operation_id
    fingerprint = hashlib.sha256(canonical(request.model_dump(exclude={'confirmed'}))).hexdigest()
    prior = session.scalar(select(VaultMaterialization).where(VaultMaterialization.source_key == source_key))
    if prior:
        if prior.result.get('fingerprint') != fingerprint:
            raise VaultError('operation_id_reused')
        return prior.result
    current = read_document(session, vault.vault_id, request.document_id, settings)
    if current['archived']:
        raise VaultError('generated_target_archived')
    if current['revision'] != request.base_revision:
        raise VaultError('revision_changed_review_required')
    merged, counts = preserved_merge(request.local_content, current['content'])
    preview = {'status': 'preview', 'document_id': current['document_id'],
        'revision': current['revision'], 'user_prose_preserved': True, **counts}
    if not request.confirmed:
        return preview
    if counts['missing_blocks']:
        receipt = mutate(session, vault.vault_id, 'cloud-worker', Mutation(
            operation_id='cutover-' + hashlib.sha256(source_key.encode()).hexdigest(),
            kind='update', document_id=current['document_id'], base_revision=current['revision'],
            content=merged), settings, source='cloud_generated')
    else:
        receipt = {'document_id': current['document_id'], 'revision': current['revision'],
                   'checksum': current['checksum']}
    result = {**receipt, **counts, 'status': 'preserved_online',
              'user_prose_preserved': True, 'fingerprint': fingerprint}
    session.add(VaultMaterialization(vault_id=vault.vault_id, source_key=source_key, result=result))
    session.flush()
    return result
