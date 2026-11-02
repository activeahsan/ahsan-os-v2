from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

from sqlalchemy import select

from ahsan_os.database import SessionLocal, create_schema
from ahsan_os.models import SourceArtifact
from ahsan_os.schemas import EventCreate, PrivacyClass
from ahsan_os.services.event_store import create_event
from ahsan_os.settings import get_settings


SOURCE = Path("history/ahsan_os_project_context.json")


def main() -> None:
    settings = get_settings()
    create_schema()
    document = json.loads(SOURCE.read_text(encoding="utf-8"))
    with SessionLocal() as session:
        for source in document["sources"]:
            canonical = json.dumps(source, sort_keys=True, separators=(",", ":")).encode("utf-8")
            checksum = hashlib.sha256(canonical).hexdigest()
            artifact = session.scalar(
                select(SourceArtifact).where(SourceArtifact.checksum == checksum)
            )
            if artifact is None:
                artifact = SourceArtifact(
                    source="chatgpt_project_chat",
                    source_reference=f"{source['title']} ({source['thread_id']})",
                    checksum=checksum,
                    artifact_type="historical_context_manifest",
                )
                session.add(artifact)
            occurred = datetime.fromisoformat(source["created_at"].replace("Z", "+00:00"))
            for category in ("user_authored_facts", "decisions_and_preferences"):
                for index, statement in enumerate(source[category]):
                    item_hash = hashlib.sha256(statement.encode("utf-8")).hexdigest()[:16]
                    create_event(
                        session,
                        EventCreate(
                            source="chatgpt_history",
                            source_event_id=f"{source['thread_id']}:{category}:{index}:{item_hash}",
                            event_type=f"history.{category}",
                            occurred_at_utc=occurred,
                            source_timezone="UTC",
                            operational_timezone=settings.operational_timezone,
                            privacy_class=PrivacyClass.NON_SENSITIVE,
                            payload={
                                "safe_summary": statement,
                                "chat_title": source["title"],
                                "source_reference": source["thread_id"],
                                "evidence_role": "user_authored",
                            },
                            confidence=1.0,
                        ),
                        settings,
                    )
            for index, hypothesis in enumerate(source["assistant_hypotheses"]):
                create_event(
                    session,
                    EventCreate(
                        source="chatgpt_history",
                        source_event_id=f"{source['thread_id']}:assistant_hypothesis:{index}",
                        event_type="history.assistant_hypothesis",
                        occurred_at_utc=occurred,
                        source_timezone="UTC",
                        operational_timezone=settings.operational_timezone,
                        privacy_class=PrivacyClass.NON_SENSITIVE,
                        payload={
                            "safe_summary": hypothesis,
                            "chat_title": source["title"],
                            "source_reference": source["thread_id"],
                            "evidence_role": "hypothesis_not_fact",
                        },
                        confidence=0.25,
                    ),
                    settings,
                )
        session.commit()
    print(f"Imported context from {len(document['sources'])} project chats without promoting assistant claims to facts.")


if __name__ == "__main__":
    main()
