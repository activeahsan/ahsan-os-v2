from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import secrets
import subprocess
import tkinter
from pathlib import Path

from dotenv import dotenv_values

from ahsan_os.crypto import decrypt_secret, encrypt_secret, read_key


CORE_ROOT = Path(__file__).resolve().parents[1]
STORE_PATH = CORE_ROOT / "data" / "staging" / "railway-secrets.bin"
BACKUP_KEY_PATH = CORE_ROOT / "data" / "keys" / "backup_encryption.key"
TELEGRAM_TOKEN_PATTERN = re.compile(r"^\d{5,20}:[A-Za-z0-9_-]{20,}$")
GOOGLE_CLIENT_ID_PATTERN = re.compile(r"^[0-9]+-[A-Za-z0-9_-]+\.apps\.googleusercontent\.com$")
GOOGLE_CLIENT_SECRET_PATTERN = re.compile(r"^GOCSPX-[A-Za-z0-9_-]+$")
PUBLIC_BASE_URL = "https://api-production-c68a.up.railway.app"


def _persist_secrets(values: dict[str, str]) -> None:
    key = read_key(BACKUP_KEY_PATH)
    STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STORE_PATH.write_bytes(encrypt_secret(json.dumps(values).encode("utf-8"), key))
    if os.name == "nt":
        subprocess.run(
            ["icacls", str(STORE_PATH), "/inheritance:r", "/grant:r", f"{getpass.getuser()}:F"],
            check=True,
            capture_output=True,
            text=True,
        )


def _read_telegram_token_from_clipboard() -> str:
    root = tkinter.Tk()
    root.withdraw()
    try:
        token = root.clipboard_get().strip()
    finally:
        root.destroy()
    if not TELEGRAM_TOKEN_PATTERN.fullmatch(token):
        raise RuntimeError("Clipboard does not contain a valid Telegram bot token")
    return token


def _read_clipboard_secret(pattern: re.Pattern[str], label: str) -> str:
    root = tkinter.Tk()
    root.withdraw()
    try:
        value = root.clipboard_get().strip()
    finally:
        root.destroy()
    if not pattern.fullmatch(value):
        raise RuntimeError(f"Clipboard does not contain a valid {label}")
    return value


def _load_or_create_secrets() -> dict[str, str]:
    key = read_key(BACKUP_KEY_PATH)
    if STORE_PATH.exists():
        plaintext = decrypt_secret(STORE_PATH.read_bytes(), key)
        return json.loads(plaintext.decode("utf-8"))

    values = {
        "TELEGRAM_WEBHOOK_SECRET": secrets.token_urlsafe(32),
        "CORE_SERVICE_SECRET": secrets.token_urlsafe(32),
        "SYNC_SERVICE_SECRET": secrets.token_urlsafe(32),
        "HEALTH_INGEST_SECRET": secrets.token_urlsafe(32),
        "SHEETS_WEBHOOK_SECRET": secrets.token_urlsafe(32),
    }
    _persist_secrets(values)
    return values


def _set_variable(railway: str, service: str, name: str, value: str) -> None:
    result = subprocess.run(
        [
            railway,
            "variable",
            "set",
            name,
            "--stdin",
            "--service",
            service,
            "--skip-deploys",
            "--json",
        ],
        cwd=CORE_ROOT,
        input=value + "\n",
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Railway rejected {name} for {service}: {result.stderr.strip()}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Configure private Railway staging variables")
    parser.add_argument("--railway", required=True, help="Path to the authenticated Railway CLI")
    parser.add_argument(
        "--telegram-token-from-clipboard",
        action="store_true",
        help="Import the staging Telegram token from the Windows clipboard without printing it",
    )
    parser.add_argument(
        "--only-telegram-token",
        action="store_true",
        help="Update only the already-encrypted staging Telegram token",
    )
    parser.add_argument(
        "--google-client-id",
        help="Google OAuth client ID (not a secret)",
    )
    parser.add_argument(
        "--google-client-secret-from-clipboard",
        action="store_true",
        help="Import the Google OAuth client secret from the Windows clipboard without printing it",
    )
    parser.add_argument(
        "--only-google-oauth",
        action="store_true",
        help="Update only Google OAuth and public callback configuration",
    )
    args = parser.parse_args()

    local = dotenv_values(CORE_ROOT / ".env")
    openai_key = str(local.get("OPENAI_API_KEY") or "")
    allowed_user = str(local.get("TELEGRAM_ALLOWED_USER_ID") or "")
    if not openai_key or not allowed_user:
        raise RuntimeError("The existing local environment is missing OpenAI or allowed-user configuration")

    generated = _load_or_create_secrets()
    if args.telegram_token_from_clipboard:
        generated["TELEGRAM_STAGING_BOT_TOKEN"] = _read_telegram_token_from_clipboard()
        _persist_secrets(generated)
    if args.google_client_id:
        if not GOOGLE_CLIENT_ID_PATTERN.fullmatch(args.google_client_id):
            raise RuntimeError("Invalid Google OAuth client ID")
        generated["GOOGLE_CLIENT_ID"] = args.google_client_id
    if args.google_client_secret_from_clipboard:
        generated["GOOGLE_CLIENT_SECRET"] = _read_clipboard_secret(
            GOOGLE_CLIENT_SECRET_PATTERN,
            "Google OAuth client secret",
        )
    if args.google_client_id or args.google_client_secret_from_clipboard:
        _persist_secrets(generated)
    shared = {
        **generated,
        "DATABASE_URL": "${{Postgres.DATABASE_URL}}",
        "ENVIRONMENT": "staging",
        "PUBLIC_BASE_URL": PUBLIC_BASE_URL,
        "TELEGRAM_ALLOWED_USER_ID": allowed_user,
        "OPENAI_API_KEY": openai_key,
        "OPENAI_MODEL": "gpt-6-luna",
        "TRANSCRIPTION_MODEL": "gpt-4o-mini-transcribe",
        "OPENAI_MONTHLY_ALERT_USD": "3",
        "OPENAI_MONTHLY_HARD_CEILING_USD": "5",
        "OPENAI_INPUT_COST_PER_MILLION": "0.10",
        "OPENAI_OUTPUT_COST_PER_MILLION": "0.50",
        "OPERATIONAL_TIMEZONE": "Asia/Karachi",
        "OPERATIONAL_DAY_CUTOFF_HOUR": "6",
        "RECOVERY_CHECKIN": "13:00",
        "PREWORK_CHECKIN": "17:15",
        "NIGHT_CHECKIN": "03:30",
        "GOOGLE_TOKEN_ENCRYPTION_KEY": read_key(CORE_ROOT / "data" / "keys" / "google_token_encryption.key"),
        "GOOGLE_OAUTH_REDIRECT_URI": f"{PUBLIC_BASE_URL}/oauth/google/callback",
        "GOOGLE_SHEET_ID": "1jSDm7pr6MP8Gy29P8lcEfJPdzYkMEYxpGROq3Q4gFJo",
        "WORKER_PUBLIC_KEY": read_key(CORE_ROOT / "data" / "keys" / "windows_public.key"),
    }

    counts: dict[str, int] = {}
    for service, role in (("api", "api"), ("worker", "worker")):
        if args.only_telegram_token:
            values = {"TELEGRAM_STAGING_BOT_TOKEN": generated["TELEGRAM_STAGING_BOT_TOKEN"]}
        elif args.only_google_oauth:
            try:
                values = {
                    "GOOGLE_CLIENT_ID": generated["GOOGLE_CLIENT_ID"],
                    "GOOGLE_CLIENT_SECRET": generated["GOOGLE_CLIENT_SECRET"],
                    "GOOGLE_OAUTH_REDIRECT_URI": shared["GOOGLE_OAUTH_REDIRECT_URI"],
                    "PUBLIC_BASE_URL": shared["PUBLIC_BASE_URL"],
                }
            except KeyError as exc:
                raise RuntimeError("Encrypted store is missing Google OAuth credentials") from exc
        else:
            values = {**shared, "SERVICE_ROLE": role}
        for name, value in values.items():
            _set_variable(args.railway, service, name, value)
        counts[service] = len(values)

    print(json.dumps({"configured": counts, "secret_store": "encrypted", "values_printed": False}))


if __name__ == "__main__":
    main()
