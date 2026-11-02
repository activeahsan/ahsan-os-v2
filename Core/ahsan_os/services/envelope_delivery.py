"""New recipient selection is gated; Windows private keys never enter cloud."""
from ..crypto import seal, read_key
from ..privacy import deterministic_privacy
from ..schemas import PrivacyClass


def seal_for_delivery(plaintext, settings, *, privacy_class=None):
    # Fail closed even at legacy callers that have not supplied a disposition.
    restricted = (privacy_class == PrivacyClass.LOCAL_ONLY or
                  deterministic_privacy(plaintext.decode('utf-8', errors='replace')) == PrivacyClass.LOCAL_ONLY)
    cloud = settings.cloud_vault_enabled and settings.cloud_vault_materialization_enabled and not restricted
    key = settings.cloud_vault_public_key if cloud else settings.worker_public_key or read_key(settings.worker_public_key_path)
    if not key:
        raise ValueError('delivery key unavailable')
    ciphertext, checksum = seal(plaintext,key)
    return ciphertext,checksum,{'recipient_type':'cloud' if cloud else 'windows',
        'key_id':settings.cloud_vault_key_id if cloud else 'windows-legacy'}
