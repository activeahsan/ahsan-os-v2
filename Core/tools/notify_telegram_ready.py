"""One-time readiness notification to the authorized owner account."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx


CORE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))

from config import load_settings  # noqa: E402


def main() -> None:
    settings = load_settings()
    if settings.allowed_user_id is None:
        raise RuntimeError("No authorized Telegram user is configured")
    response = httpx.post(
        f"https://api.telegram.org/bot{settings.telegram_token}/sendMessage",
        json={
            "chat_id": settings.allowed_user_id,
            "text": (
                "Ahsan OS is back online and Obsidian has caught up. "
                "Try /recall CA studies to search notes, or /save followed by exact text to store a note. "
                "I will show you its path and what was saved."
            ),
        },
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError("Telegram rejected the readiness message")
    print(json.dumps({"delivered": True, "message_id": payload["result"]["message_id"]}))


if __name__ == "__main__":
    main()
