"""Serialize owner mutations even before that owner's profile exists."""
import hashlib
from sqlalchemy import select, text
from ..models import Profile


def lock_owner(session, user_id):
    if session.get_bind().dialect.name == 'postgresql':
        identity = int.from_bytes(hashlib.sha256(user_id.encode()).digest()[:8], 'big', signed=True)
        session.execute(text('SELECT pg_advisory_xact_lock(:identity)'), {'identity': identity})
    profile = session.scalar(select(Profile).where(Profile.user_id == user_id).with_for_update())
    if profile is None:
        profile = Profile(user_id=user_id)
        session.add(profile)
        session.flush()
    return profile
