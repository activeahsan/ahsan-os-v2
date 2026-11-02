from __future__ import annotations

import os
from pathlib import Path

from ahsan_os.crypto import generate_keypair, generate_symmetric_key
from ahsan_os.settings import get_settings


def write_private(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise RuntimeError(f"Refusing to overwrite existing key: {path}")
    path.write_text(value + "\n", encoding="ascii")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def main() -> None:
    settings = get_settings()
    if not settings.worker_private_key_path.exists():
        private_key, public_key = generate_keypair()
        write_private(settings.worker_private_key_path, private_key)
        settings.worker_public_key_path.parent.mkdir(parents=True, exist_ok=True)
        settings.worker_public_key_path.write_text(public_key + "\n", encoding="ascii")
        print(f"Created Windows private key: {settings.worker_private_key_path}")
        print(f"Created cloud-safe public key: {settings.worker_public_key_path}")
    token_key_path = settings.worker_private_key_path.parent / "google_token_encryption.key"
    if not token_key_path.exists():
        write_private(token_key_path, generate_symmetric_key())
        print("Generated Google token encryption key (store it in a password manager and Railway; it is not printed).")
    backup_key_path = settings.worker_private_key_path.parent / "backup_encryption.key"
    if not backup_key_path.exists():
        write_private(backup_key_path, generate_symmetric_key())
        print("Generated backup encryption key. Store an offline copy separately from ordinary backups.")
    private_index_key_path = settings.worker_private_key_path.parent / "private_index_encryption.key"
    if not private_index_key_path.exists():
        write_private(private_index_key_path, generate_symmetric_key())
        print("Generated private recall index key. Store it in Railway as PRIVATE_INDEX_ENCRYPTION_KEY and keep an offline recovery copy.")


if __name__ == "__main__":
    main()
