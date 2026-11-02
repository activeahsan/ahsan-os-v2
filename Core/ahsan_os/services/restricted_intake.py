"""Restricted text is never interpreted or materialized by cloud services."""
from datetime import timedelta
from sqlalchemy import select
from ..models import EncryptedEnvelope, utc_now
from .envelope_delivery import seal_for_delivery
from .telegram_delivery import queue_private_reply


def quarantine(session, settings, source_id, raw, *, external_processing=False):
    existing = session.scalar(select(EncryptedEnvelope).where(
        EncryptedEnvelope.user_id == settings.user_id,
        EncryptedEnvelope.source == 'telegram',
        EncryptedEnvelope.source_event_id == source_id))
    if existing and existing.status == 'quarantined_local_only':
        import hashlib
        if hashlib.sha256(raw).hexdigest() != existing.checksum:
            raise ValueError('Restricted update identity conflict')
        return {'ok': True, 'privacy_class': 'local_only', 'quarantined': True, 'duplicate': True}
    try:
        ciphertext, checksum, recipient = seal_for_delivery(raw, settings, privacy_class='local_only')
    except (OSError, ValueError):
        # No offline recipient: do not substitute a cloud-readable key.
        if existing:
            session.delete(existing)
        retained = False
    else:
        row = existing or EncryptedEnvelope(user_id=settings.user_id, source='telegram', source_event_id=source_id)
        row.ciphertext, row.checksum = ciphertext, checksum
        row.recipient_type, row.key_id = recipient['recipient_type'], recipient['key_id']
        row.privacy_class, row.status = 'local_only', 'quarantined_local_only'
        row.expires_at = utc_now() + timedelta(days=settings.envelope_retention_days)
        session.add(row)
        retained = True
    reply = (('Restricted message: external interpretation or transcription already occurred before this restriction was identified. No further AI processing, indexing, activity logging, or cloud-vault saving was performed. '
              if external_processing else
              'Restricted message: not sent to AI, indexed, logged as an activity, or saved to the cloud vault. ')
             + ('An offline-recipient encrypted copy is quarantined; no device delivery is claimed. ' if retained else
                'No offline encryption recipient is available, so the message was not retained by Ahsan OS. ')
             + 'Telegram already transported it to this server. Use an excluded local note for truly local-only material.')
    queue_private_reply(session, settings, source_id, reply)
    return {'ok': True, 'privacy_class': 'local_only', 'quarantined': retained}
