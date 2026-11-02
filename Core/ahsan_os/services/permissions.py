"""Server-owned capability policy. Model text cannot modify this policy."""
from pydantic import BaseModel, ConfigDict, Field
from .event_store import canonical_hash


class AssistantPermissions(BaseModel):
    model_config = ConfigDict(extra='forbid')
    version: int = Field(default=1, ge=1)
    read_records: bool = True
    web_search: bool = True
    explicit_logging: bool = True
    commitment_changes: bool = True
    calendar_changes: bool = True
    note_changes: bool = True
    corrections: bool = True
    routine_outreach: bool = True
    anomaly_questions: bool = False


def policy(session, settings):
    from ..models import Profile
    profile = session.get(Profile, settings.user_id)
    return AssistantPermissions.model_validate((profile.profile_data or {}).get('assistant_permissions', {}) if profile else {})


def policy_fingerprint(session, settings):
    return canonical_hash({'owner': settings.user_id, **policy(session,settings).model_dump()})


def require(session, settings, capability):
    if not getattr(policy(session,settings), capability, False):
        raise ValueError('This action is disabled in your assistant permissions')


def authorize_action(session, settings, operation, parameters):
    capability = {'log': 'explicit_logging', 'commitment_complete': 'explicit_logging',
        'commitment_create': 'commitment_changes', 'commitment_reschedule': 'commitment_changes',
        'commitment_approve': 'commitment_changes', 'commitment_cancel': 'commitment_changes',
        'commitment_remove':'commitment_changes','commitment_restore':'commitment_changes',
        'workspace_document_append': 'note_changes', 'canonical_correction': 'corrections', 'context_correct':'corrections'}.get(operation)
    if capability:
        require(session,settings,capability)
    removal_has_calendar=False
    if operation=='commitment_remove':
        from sqlalchemy import select
        from ..models import CalendarLink
        removal_has_calendar=bool(session.scalar(select(CalendarLink).where(CalendarLink.commitment_id==parameters.get('commitment_id'))))
    if operation.startswith('commitment_') and (removal_has_calendar or parameters.get('start') or operation in {'commitment_reschedule','commitment_approve','commitment_cancel'}):
        require(session,settings,'calendar_changes')


def save_policy(session, settings, raw, expected_version):
    from .owner_lock import lock_owner
    profile = lock_owner(session,settings.user_id)
    current = policy(session,settings)
    if current.version != expected_version:
        raise ValueError('Permission policy changed; reload before saving')
    clean = AssistantPermissions.model_validate({**current.model_dump(), **raw, 'version': current.version+1})
    profile.profile_data = {**profile.profile_data, 'assistant_permissions': clean.model_dump()}
    return clean.model_dump()
