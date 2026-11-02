from __future__ import annotations

import argparse
import json
import uuid
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

import qrcode

from ahsan_os.crypto import decrypt_secret, read_key
from ahsan_os.settings import get_settings


CORE_ROOT = Path(__file__).resolve().parents[1]
STORE_PATH = CORE_ROOT / "data" / "staging" / "railway-secrets.bin"
BACKUP_KEY_PATH = CORE_ROOT / "data" / "keys" / "backup_encryption.key"


def health_ingest_secret(configured_value: str) -> str:
    if configured_value:
        return configured_value
    if not STORE_PATH.exists() or not BACKUP_KEY_PATH.exists():
        return ""
    plaintext = decrypt_secret(STORE_PATH.read_bytes(), read_key(BACKUP_KEY_PATH))
    values = json.loads(plaintext.decode("utf-8"))
    return str(values.get("HEALTH_INGEST_SECRET", ""))


def pairing_payload(base_url: str, token: str, user_id: str) -> str:
    normalized = base_url.strip().rstrip("/")
    if not normalized.startswith("https://"):
        raise SystemExit("PulsHealth pairing requires an HTTPS public Core URL")
    uuid.UUID(user_id)
    if not token:
        raise SystemExit("HEALTH_INGEST_SECRET is not configured")
    return (
        "puls://pair?url="
        + quote(normalized, safe="")
        + "&token="
        + quote(token, safe="")
        + "&user="
        + quote(user_id, safe="")
    )


def verify_server(base_url: str, token: str, user_id: str) -> None:
    request = Request(
        base_url.rstrip("/") + "/v1/capabilities",
        headers={"Authorization": f"Bearer {token}", "X-User-ID": user_id},
    )
    with urlopen(request, timeout=20) as response:
        body = json.load(response)
    if response.status != 200 or 1 not in body.get("protocolVersions", []):
        raise SystemExit("The live Core does not advertise Puls Sync Protocol v1")


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a local-only PulsHealth pairing QR code")
    parser.add_argument("--base-url", default="https://api-production-c68a.up.railway.app")
    parser.add_argument("--output", type=Path, default=Path("outputs/pulshealth-pairing.png"))
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()

    settings = get_settings()
    token = health_ingest_secret(settings.health_ingest_secret)
    payload = pairing_payload(args.base_url, token, settings.pulshealth_user_id)
    if args.verify:
        verify_server(args.base_url, token, settings.pulshealth_user_id)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    image = qrcode.make(payload)
    image.save(args.output)
    print(f"Pairing QR created locally at {args.output.resolve()}")
    print("Delete this file immediately after the iPhone is paired.")


if __name__ == "__main__":
    main()
