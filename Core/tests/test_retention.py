from datetime import date, datetime, timedelta, timezone

from ahsan_os.models import EncryptedEnvelope, Profile
from ahsan_os.services.retention import calculate_envelope_expiry, process_envelope_retention


def test_default_and_vacation_retention_caps_at_90_days():
    received = datetime(2026, 9, 1, tzinfo=timezone.utc)
    assert calculate_envelope_expiry(received, 30, None, 90) == received + timedelta(days=30)
    assert calculate_envelope_expiry(received, 30, date(2027, 1, 1), 90) == received + timedelta(days=90)


def test_expiration_deletes_ciphertext_but_not_other_records(session):
    session.add(
        EncryptedEnvelope(
            user_id="ahsan",
            source="telegram",
            source_event_id="update:9",
            ciphertext=b"cipher",
            checksum="x" * 64,
            status="awaiting_windows",
            received_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
            expires_at=datetime(2026, 9, 1, tzinfo=timezone.utc),
        )
    )
    session.flush()
    result = process_envelope_retention(session, datetime(2026, 9, 2, tzinfo=timezone.utc))
    assert result["expired"] == 1
    assert session.query(EncryptedEnvelope).count() == 0
