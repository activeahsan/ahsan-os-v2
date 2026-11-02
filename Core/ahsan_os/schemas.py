from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from .limits import ASSISTANT_HISTORY_MESSAGE_LIMIT, ASSISTANT_HISTORY_TOTAL_LIMIT


class PrivacyClass(StrEnum):
    NON_SENSITIVE = "non_sensitive"
    SENSITIVE = "sensitive"
    LOCAL_ONLY = "local_only"
    AGGREGATE_ONLY = "aggregate_only"


class ExtractedMetric(BaseModel):
    model_config = ConfigDict(extra="forbid",allow_inf_nan=False)

    name: str = Field(min_length=1, max_length=128)
    value_number: float | None = None
    value_text: str | None = None
    unit: str | None = Field(default=None, max_length=64)
    time_start: datetime | None = None
    time_end: datetime | None = None
    confidence: float = Field(default=1.0, ge=0, le=1)

    @field_validator("value_text")
    @classmethod
    def value_is_present(cls, value: str | None, info):
        if value is None and info.data.get("value_number") is None:
            raise ValueError("metric requires value_number or value_text")
        return value


class ExtractedFact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str = Field(min_length=1, max_length=128)
    predicate: str = Field(min_length=1, max_length=128)
    value_text: str | None = Field(default=None, max_length=2000)
    value_number: float | None = None
    value_boolean: bool | None = None
    confidence: float = Field(default=1.0, ge=0, le=1)

class ExtractedCommitment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=1000)
    pillar: Literal["business", "health", "work", "learning", "ca_studies", "personal"]
    status: Literal["proposed", "confirmed", "in_progress", "completed", "cancelled"] = "proposed"
    scheduled_start: datetime | None = None
    scheduled_end: datetime | None = None
    requires_confirmation: bool = True


class AbstractContextLabel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    factor_key: Literal[
        "major_life_event",
        "bereavement_context",
        "interpersonal_stress",
        "financial_stress",
        "illness_self_reported",
        "work_conflict",
        "acute_schedule_disruption",
        "context_unspecified",
    ]
    intensity: Literal["low", "medium", "high", "unknown"] = "unknown"
    confidence: float = Field(default=1.0, ge=0, le=1)


class ExtractedActivity(BaseModel):
    model_config=ConfigDict(extra='forbid')
    source_span:str=Field(min_length=1,max_length=1000)
    pillar:Literal['business','health','work','learning','ca_studies','personal']='personal'
    metric:str|None=None
    value:float|None=Field(default=None,ge=0,allow_inf_nan=False)


class TurnAction(BaseModel):
    """A model suggestion, never ownership, target resolution or authorization."""
    model_config = ConfigDict(extra='forbid')
    operation: Literal['commitment_create','commitment_schedule','commitment_reschedule',
        'commitment_complete','commitment_remove','commitment_cancel','obsidian_save','read']
    source_span: str = Field(min_length=1, max_length=4000)
    target: str | None = Field(default=None, max_length=200)
    actual_start: datetime | None = None
    actual_end: datetime | None = None
    scheduled_start: datetime | None = None
    scheduled_end: datetime | None = None


class Interpretation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_type: str = Field(min_length=1, max_length=128)
    intent: Literal['log','recall','analysis','action','chat'] = 'log'
    activity_status: Literal['planned','started','completed'] | None = None
    journal_entry: bool = False
    pillar: Literal['business','work','health','learning','ca_studies','personal'] | None = None
    award_category: Literal['completion','outcome','capacity','review'] | None = None
    measured_activity: bool = False
    privacy_class: PrivacyClass
    occurred_at: datetime | None = None
    confidence: float = Field(default=1.0, ge=0, le=1)
    facts: list[ExtractedFact] = Field(default_factory=list)
    metrics: list[ExtractedMetric] = Field(default_factory=list)
    commitments: list[ExtractedCommitment] = Field(default_factory=list)
    completed_activities:list[ExtractedActivity]=Field(default_factory=list,max_length=8)
    unhandled_text:str|None=Field(default=None,max_length=4000)
    context_labels: list[AbstractContextLabel] = Field(default_factory=list, max_length=5)
    safe_summary: str = Field(default="", max_length=1000)
    assistant_reply: str = Field(default="Logged.", min_length=1, max_length=4000)
    requested_action: str | None = Field(default=None, max_length=128)
    actions: list[TurnAction] = Field(default_factory=list, max_length=8)
    requires_confirmation: bool = False
    reasoning_note: str | None = Field(default=None, max_length=1000)


class EventCreate(BaseModel):
    source: str
    source_event_id: str
    event_type: str
    occurred_at_utc: datetime
    source_timezone: str
    operational_timezone: str
    privacy_class: PrivacyClass
    payload: dict[str, Any] = Field(default_factory=dict)
    confidence: float = Field(default=1.0, ge=0, le=1)
    supersedes_event_id: str | None = None


class HealthMetric(BaseModel):
    name: Literal["sleep_start", "sleep_end", "sleep_duration", "steps", "workout_minutes"]
    value: float | str
    unit: str
    start_at: datetime
    end_at: datetime
    source: str = "apple_health"


class HealthIngest(BaseModel):
    submission_id: str = Field(min_length=1, max_length=256)
    timezone: str
    attempted_at: datetime
    metrics: list[HealthMetric]
    failure_category: str | None = None
    manual_intervention_required: bool = False


class SheetCorrectionIn(BaseModel):
    correction_id: str = Field(min_length=1, max_length=128)
    target_record_id: str = Field(min_length=1, max_length=128)
    field: str = Field(min_length=1, max_length=128)
    new_value: Any
    reason: str = Field(min_length=1, max_length=2000)
    effective_at: datetime
    revision: int = Field(ge=1)


class SyncPushRecord(BaseModel):
    record_type: Literal[
        "hypothesis", "goal", "commitment_status", "priority", "review_decision",
        "correction", "coaching_context", "private_document",
    ]
    record_id: str = Field(min_length=1, max_length=256)
    revision: int = Field(ge=1)
    payload: dict[str, Any]
    source_path: str


class SyncPush(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    records: list[SyncPushRecord]


class SyncAck(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    envelope_ids: list[str] = Field(default_factory=list)
    projection_job_ids: list[str] = Field(default_factory=list)


class SyncHeartbeat(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    status: Literal["healthy", "idle", "offline"] = "healthy"
    vault_revision: str | None = Field(default=None, max_length=256)


class CommandRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    command: str | None = Field(default=None, min_length=1, max_length=4000)
    source_event_id: str | None = Field(default=None, min_length=1, max_length=128)
    source_timezone: str | None = None
    operation: Literal['log','commitment_create','commitment_approve','commitment_reschedule','commitment_complete','commitment_remove','commitment_restore','archive','restore','retry_job'] | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    confirmed: bool = False


class PublicWebRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    topic: str = Field(min_length=3,max_length=240)
    confirmed: Literal[True]


class InsightCreate(BaseModel):
    hypothesis: str
    supporting_event_ids: list[str]
    counterevidence_event_ids: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0, le=1)
    first_observed_date: date
    last_observed_date: date
    matched_days: int = Field(ge=1)
    missing_data_coverage: float = Field(ge=0, le=1)


class CalendarProposal(BaseModel):
    commitment_id: str
    title: str
    start_at: datetime
    end_at: datetime
    timezone: str
    confirmed: bool = False


class DailyPulseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_event_id: str = Field(min_length=1, max_length=256)
    occurred_at: datetime
    source_timezone: str = Field(min_length=1, max_length=64)
    fields: list[Literal['mood', 'energy', 'stress']] | None = Field(default=None, min_length=1, max_length=3)
    expected_revision: int | None = Field(default=None, ge=0)
    intended_date: date | None = None
    prompt_id: str | None = Field(default=None, max_length=128)
    mood: int | None = Field(default=None, ge=0, le=10)
    energy: int | None = Field(default=None, ge=0, le=10)
    stress: int | None = Field(default=None, ge=0, le=10)
    context_tag: Literal[
        "major_life_event",
        "bereavement_context",
        "interpersonal_stress",
        "financial_stress",
        "illness_self_reported",
        "work_conflict",
        "acute_schedule_disruption",
        "helpful_conditions",
        "context_unspecified",
    ] | None = None
    timing: Literal["prework", "momentary", "retrospective"] = "momentary"

    @model_validator(mode='after')
    def at_least_one_rating(self):
        if self.fields is None and all(getattr(self, key) is None for key in ('mood','energy','stress')):
            raise ValueError("at least one pulse rating is required")
        if self.fields and (len(set(self.fields)) != len(self.fields) or
                any(getattr(self, key) is not None and key not in self.fields for key in ('mood','energy','stress'))):
            raise ValueError('Ratings must match the explicit field mask')
        return self


class ContextObservationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    factor_key: Literal[
        "major_life_event",
        "bereavement_context",
        "interpersonal_stress",
        "financial_stress",
        "illness_self_reported",
        "work_conflict",
        "acute_schedule_disruption",
        "context_unspecified",
    ]
    intensity: Literal["low", "medium", "high", "unknown"] = "unknown"
    occurred_at: datetime
    source_created_at: datetime | None = None
    source: Literal["telegram", "obsidian", "daily_pulse", "system"]
    source_reference: str = Field(min_length=1, max_length=256)
    evidence_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    confidence: float = Field(default=1.0, ge=0, le=1)


class RegimeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    regime_type: Literal["ramadan", "travel", "exams", "illness", "work_sprint"]
    start_date: date
    end_date: date | None = None
    explanation: str = Field(min_length=1, max_length=2000)
    comparison_effect: dict[str, Any] = Field(default_factory=dict)
    source_event_ids: list[str] = Field(default_factory=list, max_length=100)

    @field_validator("end_date")
    @classmethod
    def valid_date_range(cls, value: date | None, info):
        start = info.data.get("start_date")
        if value is not None and start is not None and value < start:
            raise ValueError("end_date must be on or after start_date")
        return value


class ReflectionAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question_id: str = Field(min_length=1, max_length=128)
    answer: str = Field(min_length=1, max_length=4000)


class PostReportReflectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_event_id: str = Field(min_length=1, max_length=256)
    occurred_at: datetime
    source_timezone: str = Field(min_length=1, max_length=64)
    answers: list[ReflectionAnswer] = Field(min_length=1, max_length=10)
    abstract_context: list[ContextObservationIn] = Field(default_factory=list, max_length=10)


from .limits import ASSISTANT_HISTORY_LIMIT


class AssistantQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=4000)
    channel: Literal["dashboard", "telegram", "system"] = "dashboard"
    private_recall: bool = False
    conversation_id: str | None = Field(default=None, min_length=1, max_length=128)
    source_event_id: str | None = Field(default=None, min_length=1, max_length=256)
    requested_scope: Literal["safe", "private", "all"] = "safe"
    current_view: Literal[
        "today", "pillars", "trends", "calendar", "coach", "insights",
        "history", "connections", "privacy", "system",
    ] = "today"
    date_from: date | None = None
    date_to: date | None = None
    history: list[dict[str, str]] = Field(default_factory=list, max_length=ASSISTANT_HISTORY_LIMIT)

    @field_validator('history')
    @classmethod
    def bounded_history(cls, value):
        if any(set(item) != {'role', 'content'} or item['role'] not in {'user', 'assistant'}
               or not 1 <= len(item['content']) <= ASSISTANT_HISTORY_MESSAGE_LIMIT for item in value):
            raise ValueError('History accepts up to eight bounded conversation messages only')
        if sum(len(item['content']) for item in value) > ASSISTANT_HISTORY_TOTAL_LIMIT:
            raise ValueError('Conversation history exceeds its total bound')
        return value


class CoachActionDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approved: bool
