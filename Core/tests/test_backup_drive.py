import hashlib
from unittest.mock import MagicMock

from ahsan_os.connectors.google import upload_encrypted_backup
from ahsan_os.settings import Settings


def test_encrypted_backup_upload_deduplicates(monkeypatch):
    payload = b"AHSANOS2\x00ciphertext"
    checksum = hashlib.sha256(payload).hexdigest()
    service = MagicMock()
    files = service.files.return_value
    files.list.return_value.execute.side_effect = [
        {"files": [{"id": "folder-1", "name": "Ahsan OS Encrypted Backups"}]},
        {"files": [{"id": "backup-1", "name": "existing.aosbak"}]},
    ]
    monkeypatch.setattr("ahsan_os.connectors.google.build", lambda *args, **kwargs: service)
    monkeypatch.setattr("ahsan_os.connectors.google.google_credentials", lambda *args: object())
    monkeypatch.setattr("ahsan_os.connectors.google.record_connection", lambda *args, **kwargs: None)
    session = MagicMock()

    result = upload_encrypted_backup(
        session,
        Settings(),
        filename="ahsan-os-v2-daily-20260930T010203Z.aosbak",
        tier="daily",
        sha256_hex=checksum,
        payload=payload,
    )

    assert result == {"status": "deduplicated", "filename": "existing.aosbak"}
    files.create.assert_not_called()


def test_encrypted_backup_upload_prunes_tier_retention(monkeypatch):
    payload = b"AHSANOS2\x00new-ciphertext"
    checksum = hashlib.sha256(payload).hexdigest()
    service = MagicMock()
    files = service.files.return_value
    existing = [{"id": f"backup-{index}", "name": f"{index}.aosbak"} for index in range(8)]
    files.list.return_value.execute.side_effect = [
        {"files": [{"id": "folder-1", "name": "Ahsan OS Encrypted Backups"}]},
        {"files": []},
        {"files": existing},
    ]
    files.create.return_value.execute.return_value = {
        "id": "backup-new",
        "name": "ahsan-os-v2-daily-20260930T010203Z.aosbak",
    }
    monkeypatch.setattr("ahsan_os.connectors.google.build", lambda *args, **kwargs: service)
    monkeypatch.setattr("ahsan_os.connectors.google.google_credentials", lambda *args: object())
    monkeypatch.setattr("ahsan_os.connectors.google.record_connection", lambda *args, **kwargs: None)
    session = MagicMock()

    result = upload_encrypted_backup(
        session,
        Settings(),
        filename="ahsan-os-v2-daily-20260930T010203Z.aosbak",
        tier="daily",
        sha256_hex=checksum,
        payload=payload,
    )

    assert result["status"] == "uploaded"
    assert result["pruned"] == 1
    files.delete.assert_called_once_with(fileId="backup-7")
