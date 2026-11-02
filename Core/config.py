from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo
import os

from dotenv import load_dotenv

load_dotenv()

@dataclass(frozen=True)
class Settings:
    telegram_token: str
    allowed_user_id: int | None
    openai_api_key: str
    vault_path: Path
    timezone_name: str
    morning_checkin: str
    prework_checkin: str
    night_checkin: str
    operational_cutoff_hour: int
    model: str
    transcription_model: str
    chat_history_messages: int
    vault_search_results: int

    @property
    def timezone(self):
        return ZoneInfo(self.timezone_name)

def load_settings() -> Settings:
    allowed_raw = os.getenv("TELEGRAM_ALLOWED_USER_ID", "").strip()
    vault_raw = os.getenv("VAULT_PATH", "").strip()

    settings = Settings(
        telegram_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        allowed_user_id=int(allowed_raw) if allowed_raw else None,
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        vault_path=Path(vault_raw) if vault_raw else Path.cwd() / "vault",
        timezone_name=os.getenv("TIMEZONE", "Asia/Karachi"),
        morning_checkin=os.getenv("MORNING_CHECKIN", "13:30"),
        prework_checkin=os.getenv("PREWORK_CHECKIN", "17:00"),
        night_checkin=os.getenv("NIGHT_CHECKIN", "03:00"),
        operational_cutoff_hour=int(os.getenv("OPERATIONAL_DAY_CUTOFF_HOUR", "6")),
        model=os.getenv("OPENAI_MODEL", "gpt-5.6-luna"),
        transcription_model=os.getenv("TRANSCRIPTION_MODEL", "gpt-4o-mini-transcribe"),
        chat_history_messages=int(os.getenv("CHAT_HISTORY_MESSAGES", "16")),
        vault_search_results=int(os.getenv("VAULT_SEARCH_RESULTS", "5")),
    )

    if not settings.telegram_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is missing from .env")
    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is missing from .env")

    return settings
