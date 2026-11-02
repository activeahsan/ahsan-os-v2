from __future__ import annotations

import json
import os
import subprocess
import getpass
from pathlib import Path

from dotenv import set_key

from ahsan_os.crypto import decrypt_secret, read_key


CORE_ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = CORE_ROOT / ".env"
STORE_PATH = CORE_ROOT / "data" / "staging" / "railway-secrets.bin"
BACKUP_KEY_PATH = CORE_ROOT / "data" / "keys" / "backup_encryption.key"
VAULT_PATH = CORE_ROOT.parent / "Vault"


def main() -> None:
    values = json.loads(
        decrypt_secret(STORE_PATH.read_bytes(), read_key(BACKUP_KEY_PATH)).decode("utf-8")
    )
    updates = {
        "CORE_API_URL": "https://api-production-c68a.up.railway.app",
        "SYNC_SERVICE_SECRET": values["SYNC_SERVICE_SECRET"],
        "VAULT_PATH": str(VAULT_PATH),
        "WINDOWS_WORKER_ID": "ahsan-windows",
        "SYNC_INTERVAL_SECONDS": "60",
        "WORKER_PRIVATE_KEY_PATH": str(CORE_ROOT / "data" / "keys" / "windows_private.key"),
        "WORKER_PUBLIC_KEY_PATH": str(CORE_ROOT / "data" / "keys" / "windows_public.key"),
    }
    for name, value in updates.items():
        set_key(str(ENV_PATH), name, value, quote_mode="always")
    if os.name == "nt":
        subprocess.run(
            ["icacls", str(ENV_PATH), "/inheritance:r", "/grant:r", f"{getpass.getuser()}:F"],
            check=True,
            capture_output=True,
            text=True,
        )
    print(json.dumps({"configured": sorted(updates), "secret_values_printed": False}))


if __name__ == "__main__":
    main()
