from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Event, Profile, XPLedger


SCORING_VERSION = "v2-60-25-10-5"
CATEGORY_CAPS = {
    "completion": Decimal("60"),
    "outcome": Decimal("25"),
    "capacity": Decimal("10"),
    "review": Decimal("5"),
}


def xp_receipt(session, event):
    """Explain actual ledger credit, never the amount merely requested."""
    rows=list(session.scalars(select(XPLedger).where(XPLedger.event_id==event.event_id)
                             .order_by(XPLedger.category)))
    if rows:
        evidence='; evidence is self-reported.' if event.payload.get('evidence_kind')=='self_reported' else '.'
        return 'XP: '+', '.join(f'{row.points.normalize():f} {row.category}' for row in rows)+evidence
    if event.privacy_class=='local_only':
        return 'No XP: local-only details are excluded from cloud scoring.'
    if event.event_type.startswith('plan.') or event.payload.get('status') in {'planned','started','proposed','in_progress'}:
        return 'No XP: planned and started activities do not qualify.'
    eligible=_eligible_award(event)
    if eligible:
        return 'No additional XP: the daily '+eligible[0]+' cap has been reached.'
    if event.event_type.startswith('capacity.'):
        return 'No XP: Capacity requires a completed, measured exercise or recovery activity with evidence.'
    return 'No XP: this record does not meet a scoring category’s completion and evidence rules.'


def _eligible_award(event: Event) -> tuple[str, Decimal, str] | None:
    if event.supersedes_event_id or event.privacy_class == 'local_only':
        return None
    payload = event.payload
    status = str(payload.get("status", "")).lower()
    evidence = payload.get("evidence")
    if event.event_type.startswith("plan.") or status in {"planned", "proposed", "started", "in_progress"}:
        return None
    if event.event_type.startswith("completion.") and status == "completed" and evidence:
        return "completion", Decimal('10') if event.source in {'telegram','dashboard_command'} else Decimal(str(payload.get("xp", 10))), "verified completion"
    if event.event_type.startswith("outcome.") and evidence:
        return "outcome", Decimal('5') if event.source in {'telegram','dashboard_command'} else Decimal(str(payload.get("xp", 5))), "real outcome"
    if event.event_type.startswith("capacity.") and payload.get("measured") and status == 'completed' and evidence:
        return "capacity", Decimal('2') if event.source in {'telegram','dashboard_command'} else Decimal(str(payload.get("xp", 2))), "capacity and recovery"
    if event.event_type.startswith("review.") and status == "completed":
        return "review", Decimal('1') if event.source in {'telegram','dashboard_command'} else Decimal(str(payload.get("xp", 1))), "review and correction"
    return None


def award_for_event(session: Session, event: Event) -> XPLedger | None:
    # One owner lock serializes concurrent awards and daily-cap calculations.
    from .owner_lock import lock_owner
    lock_owner(session, event.user_id)
    award = _eligible_award(event)
    if award is None:
        return None
    category, requested, reason = award
    existing = session.scalar(
        select(XPLedger).where(
            XPLedger.event_id == event.event_id,
            XPLedger.scoring_version == SCORING_VERSION,
            XPLedger.category == category,
        )
    )
    if existing:
        return existing
    already = session.scalar(
        select(func.coalesce(func.sum(XPLedger.points), 0)).join(Event, XPLedger.event_id == Event.event_id).where(
            Event.user_id == event.user_id,
            XPLedger.operational_date == event.operational_date,
            XPLedger.scoring_version == SCORING_VERSION,
            XPLedger.category == category,
        )
    )
    remaining = max(Decimal("0"), CATEGORY_CAPS[category] - Decimal(str(already)))
    points = min(max(requested, Decimal("0")), remaining)
    if points == 0:
        return None
    row = XPLedger(
        event_id=event.event_id,
        scoring_version=SCORING_VERSION,
        category=category,
        points=points,
        reason=reason,
        evidence={"event_id": event.event_id},
        operational_date=event.operational_date,
    )
    session.add(row)
    session.flush()
    return row
