from __future__ import annotations

import json
import urllib.request
from pathlib import Path

from ahsan_os.crypto import decrypt_secret, read_key


CORE_ROOT = Path(__file__).resolve().parents[1]
STORE_PATH = CORE_ROOT / "data" / "staging" / "railway-secrets.bin"
BACKUP_KEY_PATH = CORE_ROOT / "data" / "keys" / "backup_encryption.key"
OAUTH_START_URL = "https://api-production-c68a.up.railway.app/oauth/google/start"


def main() -> None:
    key = read_key(BACKUP_KEY_PATH)
    values = json.loads(decrypt_secret(STORE_PATH.read_bytes(), key).decode("utf-8"))
    request = urllib.request.Request(
        OAUTH_START_URL,
        headers={"Authorization": f"Bearer {values['CORE_SERVICE_SECRET']}"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.load(response)
    authorization_url = payload.get("authorization_url")
    if not isinstance(authorization_url, str) or not authorization_url.startswith("https://accounts.google.com/"):
        raise RuntimeError("Core returned an invalid Google authorization URL")
    print(authorization_url)


if __name__ == "__main__":
    main()
