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
    plaintext = decrypt_secret(STORE_PATH.read_bytes(), read_key(BACKUP_KEY_PATH))
    return json.loads(plaintext.decode("utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify staging without printing private payloads")
    parser.add_argument("--base-url", required=True)
    args = parser.parse_args()

    secret = _load_secrets()["CORE_SERVICE_SECRET"]
    headers = {"Authorization": f"Bearer {secret}"}
    with httpx.Client(base_url=args.base_url.rstrip("/"), headers=headers, timeout=30.0) as client:
        history = client.get("/v1/dashboard/history")
        system = client.get("/v1/dashboard/system")
        connections = client.get("/v1/connections/status")
        for response in (history, system, connections):
            response.raise_for_status()

    events = history.json().get("events", [])
    latest = events[0] if events else {}
    safe_latest = {
        key: latest.get(key)
        for key in (
            "event_id",
            "source",
            "source_event_id",
            "event_type",
            "operational_date",
            "privacy_class",
            "confidence",
            "schema_version",
        )
    }
    safe_connections = [
        {
            "integration": item.get("integration"),
            "status": item.get("status"),
            "manual_intervention_required": item.get("manual_intervention_required"),
        }
        for item in connections.json().get("connections", [])
    ]
    print(
        json.dumps(
            {
                "event_count_returned": len(events),
                "latest_event": safe_latest,
                "system": system.json(),
                "connections": safe_connections,
                "secrets_or_payloads_printed": False,
            }
        )
    )


if __name__ == "__main__":
    main()
