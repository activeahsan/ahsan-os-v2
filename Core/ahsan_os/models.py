from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def new_id() -> str:
    return str(uuid.uuid4())


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (
        UniqueConstraint("source", "source_event_id", name="uq_events_source_source_event_id"),
        Index("ix_events_user_operational_date", "user_id", "operational_date"),
        Index("ix_events_type_occurred", "event_type", "occurred_at_utc"),
    )

    event_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(256), nullable=False)
    event_type: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    occurred_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source_timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    operational_timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    operational_date: Mapped[date] = mapped_column(Date, nullable=False)
    time_policy_version: Mapped[int] = mapped_column(nullable=False,default=1,server_default='1')
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    privacy_class: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False, default=Decimal("1"))
    schema_version: Mapped[int] = mapped_column(nullable=False, default=1)
    supersedes_event_id: Mapped[str | None] = mapped_column(
        ForeignKey("events.event_id", ondelete="RESTRICT"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)

    supersedes: Mapped["Event | None"] = relationship(remote_side=[event_id], uselist=False)


class Fact(Base):
    __tablename__ = "facts"
    __table_args__ = (Index("ix_facts_subject_predicate_current", "subject", "predicate", "is_current"),)

    fact_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    event_id: Mapped[str] = mapped_column(ForeignKey("events.event_id", ondelete="RESTRICT"), nullable=False)
    subject: Mapped[str] = mapped_column(String(128), nullable=False)
    predicate: Mapped[str] = mapped_column(String(128), nullable=False)
    value: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    superseded_by_fact_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class Metric(Base):
    __tablename__ = "metrics"
    __table_args__ = (
        UniqueConstraint(
            "metric_name", "source", "time_start_utc", "time_end_utc", "payload_hash",
            name="uq_metrics_source_window_hash",
        ),
        Index("ix_metrics_name_operational_date", "metric_name", "operational_date"),
    )

    metric_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    event_id: Mapped[str] = mapped_column(ForeignKey("events.event_id", ondelete="RESTRICT"), nullable=False)
    metric_name: Mapped[str] = mapped_column(String(128), nullable=False)
    value_number: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    value_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    unit: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    time_start_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    time_end_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    operational_date: Mapped[date] = mapped_column(Date, nullable=False)
    confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False, default=Decimal("1"))
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    provenance: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class Commitment(Base):
    __tablename__ = "commitments"

    commitment_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    event_id: Mapped[str] = mapped_column(ForeignKey("events.event_id", ondelete="RESTRICT"), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    pillar: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="proposed")
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scheduled_start_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scheduled_end_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    evidence_event_id: Mapped[str | None] = mapped_column(ForeignKey("events.event_id"), nullable=True)
    revision: Mapped[int] = mapped_column(nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (Index("ix_conversations_source_created", "source", "created_at"),)

    conversation_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    event_id: Mapped[str | None] = mapped_column(ForeignKey("events.event_id"), nullable=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(256), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    privacy_class: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class EncryptedEnvelope(Base):
    __tablename__ = "encrypted_envelopes"
    __table_args__ = (
        UniqueConstraint("source", "source_event_id", name="uq_envelopes_source_source_event_id"),
        Index("ix_envelopes_status_expires", "status", "expires_at"),
    )

    envelope_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(256), nullable=False)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    content_type: Mapped[str] = mapped_column(String(128), nullable=False, default="application/json")
    recipient_type: Mapped[str] = mapped_column(String(32), nullable=False, default="windows", server_default="windows")
    key_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="received")
    privacy_class: Mapped[str | None] = mapped_column(String(32), nullable=True)
    attempts: Mapped[int] = mapped_column(nullable=False, default=0)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    warned_7d_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    warned_24h_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CalendarLink(Base):
    __tablename__ = "calendar_links"
    __table_args__ = (UniqueConstraint("calendar_id", "google_event_id", name="uq_calendar_event"),)

    link_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    commitment_id: Mapped[str] = mapped_column(ForeignKey("commitments.commitment_id"), nullable=False)
    calendar_id: Mapped[str] = mapped_column(String(256), nullable=False)
    google_event_id: Mapped[str] = mapped_column(String(256), nullable=False)
    google_etag: Mapped[str | None] = mapped_column(String(256), nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SheetCorrection(Base):
    __tablename__ = "sheet_corrections"

    correction_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    target_record_id: Mapped[str] = mapped_column(String(128), nullable=False)
    field: Mapped[str] = mapped_column(String(128), nullable=False)
    new_value: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revision: Mapped[int] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Insight(Base):
    __tablename__ = "insights"

    insight_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    hypothesis: Mapped[str] = mapped_column(Text, nullable=False)
    supporting_event_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    counterevidence_event_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False)
    first_observed_date: Mapped[date] = mapped_column(Date, nullable=False)
    last_observed_date: Mapped[date] = mapped_column(Date, nullable=False)
    matched_days: Mapped[int] = mapped_column(nullable=False)
    missing_data_coverage: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    revision: Mapped[int] = mapped_column(nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class XPLedger(Base):
    __tablename__ = "xp_ledger"
    __table_args__ = (UniqueConstraint("event_id", "scoring_version", "reason", name="uq_xp_event_version_reason"),)

    xp_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    event_id: Mapped[str] = mapped_column(ForeignKey("events.event_id"), nullable=False)
    scoring_version: Mapped[str] = mapped_column(String(32), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    points: Mapped[Decimal] = mapped_column(Numeric(8, 2), nullable=False)
    reason: Mapped[str] = mapped_column(String(256), nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    operational_date: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class SourceArtifact(Base):
    __tablename__ = "source_artifacts"
    __table_args__ = (UniqueConstraint("source", "source_reference", "checksum", name="uq_source_artifact_checksum"),)

    artifact_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    source_reference: Mapped[str] = mapped_column(Text, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    artifact_type: Mapped[str] = mapped_column(String(64), nullable=False)
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class ProjectionOutbox(Base):
    __tablename__ = "projection_outbox"
    __table_args__ = (
        UniqueConstraint("dedupe_key", name="uq_projection_outbox_dedupe_key"),
        Index("ix_outbox_status_available", "status", "available_at"),
    )

    job_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    event_id: Mapped[str | None] = mapped_column(ForeignKey("events.event_id"), nullable=True)
    target: Mapped[str] = mapped_column(String(64), nullable=False)
    job_type: Mapped[str] = mapped_column(String(128), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    dedupe_key: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(nullable=False, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SyncCursor(Base):
    __tablename__ = "sync_cursors"
    __table_args__ = (UniqueConstraint("worker_id", "target", name="uq_sync_cursor_worker_target"),)

    cursor_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    worker_id: Mapped[str] = mapped_column(String(128), nullable=False)
    target: Mapped[str] = mapped_column(String(512), nullable=False)
    cursor_value: Mapped[str] = mapped_column(Text, nullable=False, default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class JobRun(Base):
    __tablename__ = "job_runs"
    __table_args__ = (Index("ix_job_runs_name_started", "job_name", "started_at"),)

    run_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    job_name: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class Profile(Base):
    __tablename__ = "profiles"

    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    profile_data: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    operational_timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="Asia/Karachi")
    travel_timezone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    travel_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    vacation_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    checkins_paused_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revision: Mapped[int] = mapped_column(nullable=False, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class ConnectionStatus(Base):
    __tablename__ = "connection_status"

    integration: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failure_category: Mapped[str | None] = mapped_column(String(128), nullable=True)
    manual_intervention_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class IntegrationCredential(Base):
    __tablename__ = "integration_credentials"

    integration: Mapped[str] = mapped_column(String(64), primary_key=True)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    key_version: Mapped[int] = mapped_column(nullable=False, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class DailyPulse(Base):
    __tablename__ = "daily_pulses"
    __table_args__ = (
        UniqueConstraint("user_id", "source_event_id", name="uq_daily_pulse_user_source_event"),
        Index("ix_daily_pulse_user_date", "user_id", "operational_date"),
    )

    pulse_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    source_event_id: Mapped[str] = mapped_column(String(256), nullable=False)
    operational_date: Mapped[date] = mapped_column(Date, nullable=False)
    occurred_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source_timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    mood: Mapped[int | None] = mapped_column(nullable=True)
    energy: Mapped[int | None] = mapped_column(nullable=True)
    stress: Mapped[int | None] = mapped_column(nullable=True)
    context_tag: Mapped[str | None] = mapped_column(String(64), nullable=True)
    timing: Mapped[str] = mapped_column(String(32), nullable=False, default="prework")
    submission_meta: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    privacy_class: Mapped[str] = mapped_column(String(32), nullable=False, default="aggregate_only")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class ContextObservation(Base):
    __tablename__ = "context_observations"
    __table_args__ = (
        UniqueConstraint("user_id", "source", "source_reference", "factor_key", name="uq_context_source_factor"),
        Index("ix_context_user_date", "user_id", "operational_date"),
    )

    observation_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    factor_key: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    intensity: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    operational_date: Mapped[date] = mapped_column(Date, nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    source_reference: Mapped[str] = mapped_column(String(256), nullable=False)
    evidence_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False, default=Decimal("1"))
    privacy_class: Mapped[str] = mapped_column(String(32), nullable=False, default="aggregate_only")
    occurred_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source_created_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class Regime(Base):
    __tablename__ = "regimes"
    __table_args__ = (Index("ix_regimes_user_dates", "user_id", "start_date", "end_date"),)

    regime_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    regime_type: Mapped[str] = mapped_column(String(32), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="proposed")
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    comparison_effect: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    source_event_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    revision: Mapped[int] = mapped_column(nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class FactorDefinition(Base):
    __tablename__ = "factor_definitions"
    __table_args__ = (UniqueConstraint("factor_key", "version", name="uq_factor_definition_version"),)

    factor_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    factor_key: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    label: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    expected_lags: Mapped[list[int]] = mapped_column(JSON, nullable=False, default=list)
    allowed_sources: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    confounders: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    bidirectional: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    limitations: Mapped[str] = mapped_column(Text, nullable=False, default="")
    research_source_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class ResearchSource(Base):
    __tablename__ = "research_sources"

    source_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_type: Mapped[str] = mapped_column(String(64), nullable=False)
    population: Mapped[str] = mapped_column(Text, nullable=False, default="")
    relevance: Mapped[str] = mapped_column(Text, nullable=False)
    limitations: Mapped[str] = mapped_column(Text, nullable=False, default="")
    reviewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class AnalysisRun(Base):
    __tablename__ = "analysis_runs"
    __table_args__ = (Index("ix_analysis_user_outcome_created", "user_id", "outcome_key", "created_at"),)

    analysis_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    outcome_key: Mapped[str] = mapped_column(String(128), nullable=False)
    model_version: Mapped[str] = mapped_column(String(32), nullable=False)
    scoring_version: Mapped[str] = mapped_column(String(32), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    eligible_days: Mapped[int] = mapped_column(nullable=False, default=0)
    training_days: Mapped[int] = mapped_column(nullable=False, default=0)
    holdout_days: Mapped[int] = mapped_column(nullable=False, default=0)
    coverage: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False, default=Decimal("0"))
    validation: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="insufficient_data")
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class FactorAttribution(Base):
    __tablename__ = "factor_attributions"
    __table_args__ = (UniqueConstraint("analysis_id", "factor_key", name="uq_attribution_analysis_factor"),)

    attribution_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    analysis_id: Mapped[str] = mapped_column(ForeignKey("analysis_runs.analysis_id", ondelete="CASCADE"), nullable=False)
    factor_key: Mapped[str] = mapped_column(String(64), nullable=False)
    direction: Mapped[str] = mapped_column(String(16), nullable=False)
    contribution_low: Mapped[Decimal | None] = mapped_column(Numeric(6, 3), nullable=True)
    contribution_high: Mapped[Decimal | None] = mapped_column(Numeric(6, 3), nullable=True)
    confidence: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    matched_days: Mapped[int] = mapped_column(nullable=False)
    coverage: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    evidence_event_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    counterevidence_event_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class ReportPeriod(Base):
    __tablename__ = "report_periods"
    __table_args__ = (
        UniqueConstraint("user_id", "period_type", "period_start", "period_end", name="uq_report_period_window"),
        Index("ix_report_user_end", "user_id", "period_end"),
    )

    report_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    period_type: Mapped[str] = mapped_column(String(16), nullable=False, default="weekly")
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    operational_timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    cutoff_hour: Mapped[int] = mapped_column(nullable=False, default=6)
    policy_meta: Mapped[dict | None] = mapped_column(JSON,nullable=True)
    event_watermark_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    input_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    snapshot_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    snapshot_locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="collecting")
    local_context_status: Mapped[str] = mapped_column(String(16), nullable=False, default="missing")
    enrichment_deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class ReportRevision(Base):
    __tablename__ = "report_revisions"
    __table_args__ = (
        UniqueConstraint("report_id", "revision_number", name="uq_report_revision_number"),
        UniqueConstraint("report_id", "input_hash", name="uq_report_revision_input"),
    )

    revision_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    report_id: Mapped[str] = mapped_column(ForeignKey("report_periods.report_id", ondelete="CASCADE"), nullable=False)
    revision_number: Mapped[int] = mapped_column(nullable=False)
    revision_type: Mapped[str] = mapped_column(String(32), nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    content: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    narrative: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    change_summary: Mapped[str] = mapped_column(Text, nullable=False)
    local_context_status: Mapped[str] = mapped_column(String(16), nullable=False)
    model_version: Mapped[str] = mapped_column(String(32), nullable=False)
    scoring_version: Mapped[str] = mapped_column(String(32), nullable=False)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class PostReportReflection(Base):
    __tablename__ = "post_report_reflections"
    __table_args__ = (UniqueConstraint("user_id", "source_event_id", name="uq_reflection_user_source_event"),)

    reflection_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    referenced_report_id: Mapped[str] = mapped_column(ForeignKey("report_periods.report_id"), nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(256), nullable=False)
    operational_date: Mapped[date] = mapped_column(Date, nullable=False)
    answers: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    abstract_context: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class CoachAction(Base):
    __tablename__ = "coach_actions"
    __table_args__ = (UniqueConstraint("user_id", "idempotency_key", name="uq_coach_action_idempotency"),)

    action_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    action_type: Mapped[str] = mapped_column(String(64), nullable=False)
    proposal: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="proposed")
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    source_analysis_id: Mapped[str | None] = mapped_column(ForeignKey("analysis_runs.analysis_id"), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class PrivateMemoryDocument(Base):
    """Encrypted, bounded-search memory used only after explicit private recall.

    The database never stores the document body in plaintext.  ``token_hmacs``
    contains keyed hashes rather than searchable words so a normal database
    read cannot disclose the private index.  The encryption key is supplied by
    the deployment environment and is intentionally not represented here.
    """

    __tablename__ = "private_memory_documents"
    __table_args__ = (
        UniqueConstraint("user_id", "document_id", name="uq_private_memory_user_document"),
        Index("ix_private_memory_user_occurred", "user_id", "occurred_at_utc"),
        Index("ix_private_memory_user_synced", "user_id", "last_synced_at"),
    )

    memory_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    document_id: Mapped[str] = mapped_column(String(256), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    source_event_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    document_type: Mapped[str] = mapped_column(String(64), nullable=False, default="note")
    revision: Mapped[int] = mapped_column(nullable=False, default=1)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    source_path_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    token_hmacs: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    occurred_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source_created_at_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    privacy_class: Mapped[str] = mapped_column(String(32), nullable=False, default="local_only")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class TelegramRecallAudit(Base):
    """Content-free audit trail for Telegram recall requests."""

    __tablename__ = "telegram_recall_audits"
    __table_args__ = (
        UniqueConstraint("user_id", "source_event_id", name="uq_recall_audit_user_source_event"),
        Index("ix_recall_audit_user_created", "user_id", "created_at"),
    )

    audit_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    source_event_id: Mapped[str] = mapped_column(String(256), nullable=False)
    query_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tools_used: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    private_context_used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    date_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    date_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="completed")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


# Register the additive vault schema for migrations and isolated test databases.
from . import vault_models as _vault_models  # noqa: E402,F401
from . import health_models as _health_models  # noqa: E402,F401
