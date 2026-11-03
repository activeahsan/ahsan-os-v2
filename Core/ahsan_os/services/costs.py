from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from ..models import JobRun, utc_now
from ..settings import Settings


def month_start_utc(now: datetime | None = None) -> datetime:
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return current.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def current_month_estimated_usd(session: Session) -> Decimal:
    rows = session.scalars(
        select(JobRun).where(
            JobRun.job_name == "openai_usage",
            JobRun.started_at >= month_start_utc(),
            JobRun.status.in_(["completed", "reserved"]),
        )
    )
    return sum((Decimal(str(row.detail.get("estimated_usd", 0))) for row in rows), Decimal("0"))


VERIFIED_RATES = {
    'gpt-5.6-luna': (Decimal('0.20'), Decimal('1.20')),
    'gpt-6-luna': (Decimal('0.10'), Decimal('0.50')),
    'gpt-6-sol': (Decimal('2.00'), Decimal('10.00')),
}
_EVALUATION = ContextVar('ahsan_evaluation_accounting', default=None)


@contextmanager
def evaluation_accounting(engine, experiment_id, *, limit=Decimal('0.25')):
    """Synthetic app state must still charge the actual shared budget ledger."""
    if not experiment_id or not Decimal('0') < limit <= Decimal('0.25'):
        raise ValueError('Invalid evaluation budget')
    token=_EVALUATION.set((engine,experiment_id,limit))
    try:yield
    finally:_EVALUATION.reset(token)


def _billing_bind(session):
    evaluation=_EVALUATION.get()
    return evaluation[0] if evaluation else session.get_bind()


def effective_rates(settings: Settings):
    # Standard text pricing verified against official model pages, 16 Oct 2026.
    # Unknown models fail closed, rather than inheriting Luna's cheap rates.
    if settings.openai_model not in VERIFIED_RATES:
        raise ValueError('Model pricing requires verification before use')
    floor = VERIFIED_RATES[settings.openai_model]
    return (max(Decimal(str(settings.openai_input_cost_per_million)),floor[0]),
            max(Decimal(str(settings.openai_output_cost_per_million)),floor[1]))


def record_openai_usage(
    session: Session,
    settings: Settings,
    *,
    input_tokens: int,
    output_tokens: int,
    operation: str,
    reservation_id: str | None = None,
    input_rate: Decimal | None = None,
    output_rate: Decimal | None = None,
    tool_cost_usd: Decimal = Decimal('0'),
) -> Decimal:
    if tool_cost_usd < 0:
        raise ValueError('Invalid tool charge')
    rates=effective_rates(settings)
    estimated = (
        Decimal(input_tokens) * (input_rate if input_rate is not None else rates[0])
        + Decimal(output_tokens) * (output_rate if output_rate is not None else rates[1])
    ) / Decimal(1_000_000) + tool_cost_usd
    if reservation_id:
        # Billing survives later validation failures or rollback of a user event.
        with Session(_billing_bind(session)) as billing:
            row = billing.get(JobRun, reservation_id)
            if row is None or row.status != 'reserved':
                raise ValueError('Invalid usage reservation')
            row.status = 'completed'
            row.finished_at = utc_now()
            row.detail = {**row.detail, 'input_tokens': input_tokens, 'output_tokens': output_tokens,
                          'estimated_usd': str(estimated.quantize(Decimal('0.000001'))),
                          'model': settings.transcription_model if operation=='voice_transcription' else settings.openai_model}
            billing.commit()
        return estimated
    row = JobRun(
        job_name="openai_usage",
        status="completed",
        finished_at=utc_now(),
        detail={
            "operation": operation,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "estimated_usd": str(estimated.quantize(Decimal("0.000001"))),
        },
    )
    session.add(row)
    session.flush()
    return estimated


def analysis_allowed(session: Session, settings: Settings, *, essential: bool) -> bool:
    if not settings.openai_api_enabled:return False
    if _EVALUATION.get():
        with Session(_billing_bind(session)) as billing:spent=current_month_estimated_usd(billing)
    else:spent = current_month_estimated_usd(session)
    return spent < Decimal(str(settings.openai_monthly_hard_ceiling_usd))


def reserve_openai_usage(session: Session, settings: Settings, *, input_bound: int,
                         output_bound: int, operation: str, input_rate: Decimal | None=None,
                         output_rate: Decimal | None=None,
                         tool_cost_usd: Decimal=Decimal('0')) -> str | None:
    """Durably reserve a conservative upper bound before the provider request.

    A timeout or unknown provider outcome retains the reservation. It cannot be
    silently freed by an event rollback or worker restart. PostgreSQL serializes
    reservations across API and worker processes with a transaction advisory lock.
    """
    if not settings.openai_api_enabled:return None
    if min(input_bound, output_bound) < 0 or tool_cost_usd < 0:
        raise ValueError('Invalid token bound')
    rates=effective_rates(settings)
    amount = (Decimal(input_bound) * (input_rate if input_rate is not None else rates[0])
              + Decimal(output_bound) * (output_rate if output_rate is not None else rates[1])) / Decimal(1_000_000) + tool_cost_usd
    if amount <= 0:
        return None  # Misconfigured free pricing must not disable the ceiling.
    with Session(_billing_bind(session)) as billing:
        if billing.bind.dialect.name == 'postgresql':
            billing.execute(text('SELECT pg_advisory_xact_lock(716013, 1)'))
        elif billing.bind.dialect.name == 'sqlite':
            billing.execute(text('BEGIN IMMEDIATE'))
        else:
            return None
        if current_month_estimated_usd(billing) + amount > Decimal(str(settings.openai_monthly_hard_ceiling_usd)):
            return None
        evaluation=_EVALUATION.get()
        if evaluation:
            rows=billing.scalars(select(JobRun).where(JobRun.job_name=='openai_usage',
                JobRun.status.in_(['reserved','completed'])))
            used=sum((Decimal(str(r.detail.get('estimated_usd',0))) for r in rows
                if r.detail.get('evaluation_id')==evaluation[1]),Decimal('0'))
            if used+amount>evaluation[2]:return None
        row = JobRun(job_name='openai_usage', status='reserved', detail={
            'operation': operation, 'estimated_usd': str(amount),
            'input_bound': input_bound, 'output_bound': output_bound,
            'model': settings.transcription_model if operation=='voice_transcription' else settings.openai_model})
        if evaluation:row.detail={**row.detail,'evaluation_id':evaluation[1]}
        billing.add(row)
        billing.commit()
        return row.run_id
