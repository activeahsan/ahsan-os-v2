from __future__ import annotations

import json
from pathlib import Path

import httpx

from ahsan_os.crypto import decrypt_secret, read_key


CORE_ROOT = Path(__file__).resolve().parents[1]
STORE_PATH = CORE_ROOT / "data" / "staging" / "railway-secrets.bin"
BACKUP_KEY_PATH = CORE_ROOT / "data" / "keys" / "backup_encryption.key"
BASE_URL = "https://api-production-c68a.up.railway.app"


def main() -> None:
    values = json.loads(
        decrypt_secret(STORE_PATH.read_bytes(), read_key(BACKUP_KEY_PATH)).decode("utf-8")
    )
    response = httpx.post(
        f"{BASE_URL}/v1/commands",
        headers={"Authorization": f"Bearer {values['CORE_SERVICE_SECRET']}"},
        json={"command": "/rematerialize obsidian health"},
        timeout=30.0,
    )
    response.raise_for_status()
    payload = response.json()
    print(json.dumps({"type": payload.get("type"), "requeued": payload.get("requeued")}))


if __name__ == "__main__":
    main()
