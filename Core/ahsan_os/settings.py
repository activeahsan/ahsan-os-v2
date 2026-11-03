from __future__ import annotations

from functools import lru_cache
from datetime import datetime,time
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """V2 configuration. Secrets are loaded only from the environment."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @model_validator(mode='after')
    def validate_time_activation(self):
        from zoneinfo import ZoneInfo
        if self.calendar_day_effective_at:
            value=self.calendar_day_effective_at
            if value.tzinfo is None or value.astimezone(ZoneInfo(self.reporting_timezone)).time().replace(tzinfo=None) != time():
                raise ValueError('Time-policy activation must be an aware midnight in the reporting timezone')
        return self

    environment: Literal["development", "test", "staging", "production"] = "development"
    database_url: str = "sqlite+pysqlite:///./data/ahsan_os_v2.sqlite3"
    public_base_url: str = "http://127.0.0.1:8000"
    core_api_url: str = "http://127.0.0.1:8000"
    windows_worker_id: str = "ahsan-windows"
    sync_interval_seconds: int = 60
    # Existing deployments retain normal behavior. Approved restoration explicitly
    # starts in observe mode, which performs no maintenance or provider work.
    worker_execution_mode: Literal['normal', 'observe', 'recover'] = 'normal'
    # Desktop recovery must not replay the retained historical outbox. Unset on
    # existing installations; set explicitly to the replacement-host boundary.
    worker_jobs_not_before: datetime | None = None

    @field_validator('worker_jobs_not_before')
    @classmethod
    def aware_worker_boundary(cls, value):
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError('Worker recovery boundary must be timezone-aware')
        return value
    worker_recovery_action_id: str = ''
    worker_recovery_fingerprint: str = ''

    telegram_bot_token: str = ""
    notification_channel: Literal['telegram','discord','disabled'] = 'telegram'
    discord_bot_token: str = ''
    discord_application_id: str = ''
    discord_owner_id: str = ''
    discord_dm_channel_id: str = ''
    # Empty means DM-only. Set only for an explicitly approved locked channel.
    discord_guild_id: str = ''
    telegram_bot_username: str = ""
    telegram_staging_bot_token: str = ""
    telegram_webhook_secret: str = ""
    telegram_allowed_user_id: int | None = None
    # Worker support is released before intake is switched on. Independent rollback.
    telegram_queued_intake_enabled: bool = False
    telegram_contextual_conversation_enabled: bool = True
    proactive_anomalies_enabled: bool = False
    telegram_web_search_enabled: bool = False

    openai_api_key: str = ""
    openai_api_enabled: bool = True
    openai_model: str = "gpt-6-luna"
    telegram_semantic_notes_enabled: bool = True
    telegram_semantic_journals_enabled: bool = True
    telegram_dialogue_context_enabled: bool = True
    telegram_natural_checkin_ack_enabled: bool = True
    # Explicit production approval is required before enabling diagnostic collection.
    conversation_diagnostics_enabled: bool = False
    telegram_natural_batch_confirmation_enabled: bool = False
    telegram_operation_state_enabled: bool = False
    chatgpt_connector_enabled: bool = False
    accountability_notifications_enabled: bool = False
    accountability_effective_at: datetime | None = None
    transcription_model: str = "gpt-4o-mini-transcribe"
    openai_monthly_alert_usd: float = 3.0
    openai_monthly_hard_ceiling_usd: float = 5.0
    openai_input_cost_per_million: float = 0.10
    openai_output_cost_per_million: float = 0.50

    vault_path: Path = Path("vault")
    operational_timezone: str = Field(
        default="Asia/Karachi",
        validation_alias=AliasChoices("OPERATIONAL_TIMEZONE", "TIMEZONE"),
    )
    operational_day_cutoff_hour: int = 6
    # Unset until an approved rollout. A past timestamp is never inferred.
    calendar_day_effective_at: datetime | None = None
    reporting_timezone: str = 'Asia/Karachi'
    report_publication_hour: int = Field(default=8,ge=0,le=23)
    recovery_checkin: str = "13:00"
    prework_checkin: str = "17:15"
    night_checkin: str = "03:30"

    core_service_secret: str = ""
    # Independent, versioned conversation keys; activation/rotation is a
    # separately approved production configuration change. Retain old keys.
    conversation_encryption_key: str = ""
    conversation_encryption_key_id: str = Field(default='v2', pattern=r'^[A-Za-z0-9_-]{1,32}$')
    conversation_legacy_keys: dict[str,str] = Field(default_factory=dict)
    conversation_legacy_service_secrets: list[str] = Field(default_factory=list)
    sync_service_secret: str = ""
    health_ingest_secret: str = ""
    healthysync_ingest_secret: str = ""
    pulshealth_user_id: str = "5ea4d000-0000-4000-8000-000000000001"
    sheets_webhook_secret: str = ""
    worker_public_key: str = ""
    worker_public_key_path: Path = Path("data/keys/windows_public.key")
    worker_private_key_path: Path = Path("data/keys/windows_private.key")

    # Private recall is deliberately feature-gated.  The key must be supplied
    # by the deployment environment; it is never written to the database,
    # vault, dashboard, or ordinary logs.
    private_recall_enabled: bool = False
    private_index_encryption_key: str = ""

    cloud_vault_enabled: bool = False
    cloud_vault_materialization_enabled: bool = False
    cloud_vault_encryption_key: str = ""
    cloud_vault_public_key: str = ""
    cloud_vault_private_key: str = ""
    cloud_vault_key_id: str = "cloud-vault-v1"
    cloud_backup_enabled: bool = False
    cloud_backup_encryption_key: str = ""
    cloud_vault_note_limit_bytes: int = 1_048_576
    cloud_vault_storage_limit_bytes: int = 104_857_600

    google_client_id: str = ""
    google_client_secret: str = ""
    google_token_encryption_key: str = ""
    google_oauth_redirect_uri: str = "http://127.0.0.1:8000/oauth/google/callback"
    google_token_path: Path = Path("data/oauth/google-token.json")
    google_calendar_id: str = ""
    google_sheet_id: str = "1jSDm7pr6MP8Gy29P8lcEfJPdzYkMEYxpGROq3Q4gFJo"

    envelope_retention_days: int = 30
    envelope_vacation_max_days: int = 90
    schema_version: int = 1
    user_id: str = "ahsan"

    @field_validator("database_url")
    @classmethod
    def normalize_database_url(cls, value: str) -> str:
        # Railway can expose the legacy postgres:// form.
        if value.startswith("postgres://"):
            return "postgresql+psycopg://" + value.removeprefix("postgres://")
        if value.startswith("postgresql://") and "+" not in value.split(":", 1)[0]:
            return "postgresql+psycopg://" + value.removeprefix("postgresql://")
        return value

    @field_validator("operational_day_cutoff_hour")
    @classmethod
    def valid_cutoff(cls, value: int) -> int:
        if not 0 <= value <= 23:
            raise ValueError("operational day cutoff must be between 0 and 23")
        return value

    def validate_for_cloud(self) -> None:
        if self.environment not in {"staging", "production"}:
            return
        required = {
            "DATABASE_URL": self.database_url if self.database_url.startswith("postgresql+") else "",
            "TELEGRAM_WEBHOOK_SECRET": self.telegram_webhook_secret,
            "TELEGRAM_ALLOWED_USER_ID": self.telegram_allowed_user_id,
            "CORE_SERVICE_SECRET": self.core_service_secret,
            "SYNC_SERVICE_SECRET": self.sync_service_secret,
            "HEALTH_INGEST_SECRET": self.health_ingest_secret,
            "SHEETS_WEBHOOK_SECRET": self.sheets_webhook_secret,
            "GOOGLE_TOKEN_ENCRYPTION_KEY": self.google_token_encryption_key,
            "WORKER_PUBLIC_KEY": self.worker_public_key,
        }
        if self.openai_api_enabled:
            required['OPENAI_API_KEY'] = self.openai_api_key
        if self.private_recall_enabled:
            required["PRIVATE_INDEX_ENCRYPTION_KEY"] = self.private_index_encryption_key
        if self.cloud_vault_enabled:
            required["CLOUD_VAULT_ENCRYPTION_KEY"] = self.cloud_vault_encryption_key
        if self.cloud_vault_materialization_enabled:
            if not self.cloud_vault_enabled:
                raise RuntimeError("Cloud materialization requires cloud vault storage")
            required["CLOUD_VAULT_PUBLIC_KEY"] = self.cloud_vault_public_key
            required["CLOUD_VAULT_PRIVATE_KEY"] = self.cloud_vault_private_key
        if self.cloud_backup_enabled:
            required["CLOUD_BACKUP_ENCRYPTION_KEY"] = self.cloud_backup_encryption_key
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise RuntimeError(f"Missing required cloud configuration: {', '.join(missing)}")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
