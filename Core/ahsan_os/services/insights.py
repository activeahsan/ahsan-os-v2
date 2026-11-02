from __future__ import annotations

from decimal import Decimal

from sqlalchemy.orm import Session

from ..models import Insight
from ..schemas import InsightCreate


def insight_status(matched_days: int) -> str:
    if matched_days < 7:
        return "tentative"
    if matched_days < 21:
        return "active"
    return "active"


def evidence_label(matched_days: int) -> str:
    if matched_days < 7:
        return "observation only"
    if matched_days < 21:
        return "possible pattern"
    return "repeated association"


def create_insight(session: Session, data: InsightCreate) -> Insight:
    if not data.supporting_event_ids:
        raise ValueError("an insight requires supporting event IDs")
    row = Insight(
        hypothesis=data.hypothesis,
        supporting_event_ids=data.supporting_event_ids,
        counterevidence_event_ids=data.counterevidence_event_ids,
        confidence=Decimal(str(data.confidence)),
        first_observed_date=data.first_observed_date,
        last_observed_date=data.last_observed_date,
        matched_days=data.matched_days,
        missing_data_coverage=Decimal(str(data.missing_data_coverage)),
        status=insight_status(data.matched_days),
    )
    session.add(row)
    session.flush()
    return row
