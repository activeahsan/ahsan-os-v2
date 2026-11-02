from __future__ import annotations

import argparse
import json
from pathlib import Path

import httpx

from ahsan_os.crypto import decrypt_secret, read_key


CORE_ROOT = Path(__file__).resolve().parents[1]
STORE_PATH = CORE_ROOT / "data" / "staging" / "railway-secrets.bin"
BACKUP_KEY_PATH = CORE_ROOT / "data" / "keys" / "backup_encryption.key"


def _load_secrets() -> dict[str, str]:
    if not STORE_PATH.exists():
        raise RuntimeError("The encrypted staging secret store does not exist")
    plaintext = decrypt_secret(STORE_PATH.read_bytes(), read_key(BACKUP_KEY_PATH))
    return json.loads(plaintext.decode("utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Configure the isolated Telegram staging webhook")
    parser.add_argument("--base-url", required=True, help="Public HTTPS URL of the staging Core API")
    args = parser.parse_args()

    secrets = _load_secrets()
    token = secrets.get("TELEGRAM_STAGING_BOT_TOKEN", "")
    webhook_secret = secrets.get("TELEGRAM_WEBHOOK_SECRET", "")
    if not token or not webhook_secret:
        raise RuntimeError("The staging Telegram token or webhook secret is missing")

    api_url = f"https://api.telegram.org/bot{token}"
    webhook_url = f"{args.base_url.rstrip('/')}/webhooks/telegram/{webhook_secret}"
    with httpx.Client(timeout=30.0) as client:
        identity = client.post(f"{api_url}/getMe").json()
        if not identity.get("ok"):
            raise RuntimeError("Telegram rejected the staging bot token")

        configured = client.post(
            f"{api_url}/setWebhook",
            json={
                "url": webhook_url,
                "secret_token": webhook_secret,
                "allowed_updates": ["message", "edited_message"],
                "drop_pending_updates": False,
            },
        ).json()
        if not configured.get("ok"):
            raise RuntimeError("Telegram rejected the staging webhook configuration")

        status = client.post(f"{api_url}/getWebhookInfo").json()
        if not status.get("ok") or status.get("result", {}).get("url") != webhook_url:
            raise RuntimeError("Telegram did not confirm the expected staging webhook")

    result = status["result"]
    print(
        json.dumps(
            {
                "configured": True,
                "bot_username": identity["result"].get("username"),
                "pending_update_count": result.get("pending_update_count", 0),
                "last_error_present": bool(result.get("last_error_message")),
                "secrets_printed": False,
            }
        )
    )


if __name__ == "__main__":
    main()
