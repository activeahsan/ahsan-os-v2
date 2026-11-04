from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import yaml


START = "<!-- AHSAN_OS:START {key} -->"
END = "<!-- AHSAN_OS:END {key} -->"


VAULT_FILES = {
    "00 Home/Ahsan OS.md": "# Ahsan OS\n\nYour human-readable operating system. Generated state is isolated below.\n",
    "01 Identity/Profile.md": "# Profile\n\nDurable personal facts only.\n",
    "01 Identity/Preferences.md": "# Preferences\n\nCommunication and workflow preferences.\n",
    "01 Identity/Operating Rules.md": "# Operating Rules\n\nFacts, interpretations, hypotheses, and advice stay distinct.\n",
    "02 Current/Current State.md": "# Current State\n",
    "02 Current/Current Week.md": "# Current Week\n",
    "02 Current/Open Loops.md": "# Open Loops\n",
    "03 Pillars/Business.md": "# Business\n",
    "03 Pillars/Health and Body.md": "# Health and Body\n",
    "03 Pillars/Work.md": "# Work\n",
    "03 Pillars/Learning.md": "# Learning\n",
    "03 Pillars/CA Studies.md": "# CA Studies\n",
    "07 Insights/Behavioral Hypotheses.md": "# Behavioral Hypotheses\n\nAI interpretations are hypotheses, never personal facts.\n",
    "07 Insights/Evidence Ledger.md": "# Evidence Ledger\n",
    "90 System/Sync Status.md": "# Sync Status\n",
    "90 System/Data Dictionary.md": "# Data Dictionary\n\nMissing values are null, never zero. Every value retains source and confidence.\n",
}


PILLAR_FILES = {
    "business": "03 Pillars/Business.md",
    "health": "03 Pillars/Health and Body.md",
    "work": "03 Pillars/Work.md",
    "learning": "03 Pillars/Learning.md",
    "study": "03 Pillars/CA Studies.md",
    "ca_studies": "03 Pillars/CA Studies.md",
}


def ensure_vault_structure(vault: Path) -> list[Path]:
    created: list[Path] = []
    for relative, content in VAULT_FILES.items():
        path = vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text(content.rstrip() + "\n", encoding="utf-8")
            created.append(path)
    for folder in (
        "04 Daily",
        "05 Evidence",
        "06 Reviews/Weekly",
        "07 Insights/Insight Inbox",
        "90 System/Conflicts",
    ):
        (vault / folder).mkdir(parents=True, exist_ok=True)
    return created


def update_generated_section(path: Path, key: str, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8") if path.exists() else f"# {path.stem}\n"
    updated = merge_generated_section(existing, key, content)
    if updated != existing:
        path.write_text(updated, encoding="utf-8")


def merge_generated_section(existing: str, key: str, content: str) -> str:
    """Pure renderer shared by filesystem and encrypted cloud storage."""
    start = START.format(key=key)
    end = END.format(key=key)
    if start in content or end in content:
        raise ValueError('generated marker appears in supplied text; review required')
    if (existing.count(start),existing.count(end)) not in ((0,0),(1,1)) or (start in existing and existing.index(start)>existing.index(end)):
        raise ValueError('generated section markers are conflicted; user prose preserved')
    block = f"{start}\n{content.rstrip()}\n{end}"
    pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.DOTALL)
    return pattern.sub(lambda _: block, existing, count=1) if pattern.search(existing) else existing.rstrip() + "\n\n" + block + "\n"


def _event_line(event: dict[str, Any]) -> str:
    payload = event.get("payload") or {}
    summary = payload.get("safe_summary") or event.get("event_type")
    confidence = event.get("confidence", 1)
    lines = [f"- `{event['event_id']}` {summary}"]
    for metric in payload.get("metrics", []):
        if not isinstance(metric, dict) or not metric.get("name") or metric.get("value") is None:
            continue
        name = str(metric["name"]).replace("_", " ").title()
        value = metric["value"]
        rendered = f"{value:g}" if isinstance(value, float) else str(value)
        unit = str(metric.get("unit", "")).strip()
        suffix = f" {unit}" if unit and unit != "iso8601" else ""
        measurement_day=metric.get('measurement_date')
        dated=f" · measured {measurement_day}" if measurement_day else ''
        lines.append(f"  - **{name}:** `{rendered}{suffix}`{dated}")
    lines.append(f"  - Source: {event.get('source')} · Confidence: {confidence}")
    return "\n".join(lines)


def materialize_event(vault: Path, event: dict[str, Any]) -> list[Path]:
    touched = []
    for relative, marker, content in event_sections(event):
        path = vault / relative
        update_generated_section(path, marker, content)
        touched.append(path)
    return touched


def event_sections(event: dict[str, Any]) -> list[tuple[str, str, str]]:
    op_date = date.fromisoformat(event["operational_date"])
    daily = f"04 Daily/{op_date:%Y}/{op_date:%m}/{op_date.isoformat()}.md"
    # One deterministic marker per event makes retries idempotent without
    # replacing earlier evidence from the same day.
    marker = f"core-event-{event['event_id']}"
    sections = [(daily, marker, _event_line(event))]
    prefix = event.get("event_type", "").split(".", 1)[0]
    if prefix in ('completion','outcome','capacity'):
        parts=event.get('event_type','').split('.')
        prefix=str((event.get('payload') or {}).get('pillar') or (parts[1] if len(parts)>1 else prefix))
    pillar_rel = PILLAR_FILES.get(prefix)
    if pillar_rel:
        sections.append((pillar_rel, marker, _event_line(event)))
    return sections


def materialize_sensitive_envelope(vault: Path, envelope: dict[str, Any], plaintext: bytes) -> Path:
    relative, marker, content = envelope_section(envelope, plaintext)
    path = vault / relative
    update_generated_section(path, marker, content)
    return path


def envelope_section(envelope: dict[str, Any], plaintext: bytes) -> tuple[str, str, str]:
    try:
        payload = json.loads(plaintext)
    except json.JSONDecodeError:
        payload = {"raw_text": plaintext.decode("utf-8", errors="replace")}
    telegram = payload.get("telegram_update", payload)
    if payload.get("obsidian_write"):
        return obsidian_write_section(payload["obsidian_write"])
    message = telegram.get("message") or telegram.get("edited_message") or {}
    reflection = payload.get("post_report_reflection")
    if reflection:
        rendered_answers = "\n\n".join(
            f"### {item.get('question_id', 'reflection')}\n{item.get('answer', '')}"
            for item in reflection.get("answers", [])
        )
        text = (
            f"# Post-report reflection\n\n"
            f"Report period: {reflection.get('period_start')} to {reflection.get('period_end')}\n\n"
            f"{rendered_answers}"
        )
        try:
            timestamp = datetime.fromisoformat(str(reflection.get("occurred_at")).replace("Z", "+00:00"))
        except ValueError:
            timestamp = datetime.now(timezone.utc)
    else:
        text = payload.get("voice_transcript") or message.get("text") or message.get("caption") or payload.get("raw_text", "")
        timestamp = datetime.fromtimestamp(message.get("date", int(datetime.now().timestamp())), tz=timezone.utc)
    day = timestamp.date()
    path = f"05 Evidence/{day:%Y}/{day:%m}/{day.isoformat()}.md"
    marker = f"envelope-{envelope['envelope_id']}"
    content = (
        f"## {timestamp.isoformat()}\n"
        f"- source: {envelope.get('source')}\n"
        f"- source_event_id: {envelope.get('source_event_id')}\n"
        f"- privacy_class: {envelope.get('privacy_class')}\n\n"
        f"{str(text).strip()}"
    )
    return path, marker, content


def materialize_obsidian_write(vault: Path, write: dict[str, Any]) -> Path:
    relative, marker, content = obsidian_write_section(write)
    path = vault / relative
    update_generated_section(path, marker, content)
    return path


def obsidian_write_section(write: dict[str, Any]) -> tuple[str, str, str]:
    """Materialize an explicitly confirmed Telegram write without overwriting prose."""
    text = str(write.get("text", "")).strip()
    if not text or len(text) > 20_000:
        raise ValueError("invalid Obsidian write payload")
    action_id = re.sub(r"[^A-Za-z0-9_-]", "", str(write.get("action_id", "write")))[:80] or "write"
    timestamp = str(write.get("occurred_at") or datetime.now(timezone.utc).isoformat())
    path = "07 Insights/Insight Inbox/Telegram Saves.md"
    content = f"## {timestamp}\n\n{text}"
    return path, f"telegram-write-{action_id}", content


def write_conflict(vault: Path, conflict: dict[str, Any]) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = vault / "90 System/Conflicts" / f"{stamp}-{conflict.get('record_id', 'unknown')}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# Sync Conflict\n\n"
        + "\n".join(f"- {key}: {value}" for key, value in conflict.items())
        + "\n\nResolve the competing revisions manually, then increment `revision`.\n",
        encoding="utf-8",
    )
    return path


def parse_marked_note(path: Path, vault: Path) -> dict[str, Any] | None:
    text = path.read_text(encoding="utf-8")
    return parse_marked_text(text,str(path.relative_to(vault)).replace('\\','/'))


def parse_marked_text(text: str, source_path: str) -> dict[str, Any] | None:
    if not text.startswith("---\n"):
        return None
    try:
        _, frontmatter, body = text.split("---", 2)
    except ValueError:
        return None
    # Obsidian templates can contain placeholders such as {{date}} that only
    # become valid YAML after expansion. Ignore all unmarked frontmatter and
    # run the strict parser only for explicitly opted-in write-back records.
    if not re.search(r"(?mi)^sync_to_core\s*:\s*true\s*$", frontmatter):
        return None
    metadata = yaml.safe_load(frontmatter) or {}
    if not isinstance(metadata,dict):
        raise ValueError('invalid marked-note frontmatter')
    if metadata.get("sync_to_core") is not True:
        return None
    record_type = metadata.get("record_type")
    if record_type not in {"hypothesis", "goal", "commitment_status", "priority", "review_decision", "correction"}:
        raise ValueError('unsupported marked-note record_type')
    record_id = str(metadata.get("record_id", "")).strip()
    revision = int(metadata.get("revision", 0))
    if not record_id or revision < 1:
        raise ValueError('record_id and revision are required')
    return {
        "record_type": record_type,
        "record_id": record_id,
        "revision": revision,
        "payload": {"body": body.strip(), "fields": {k: v for k, v in metadata.items() if k not in {"sync_to_core", "record_type", "record_id", "revision"}}},
        "source_path": source_path,
    }


def scan_marked_notes(vault: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path in vault.rglob("*.md"):
        if "90 System/Conflicts" in str(path).replace("\\", "/"):
            continue
        record = parse_marked_note(path, vault)
        if record:
            records.append(record)
    return records


COACHING_PATTERNS = {
    "bereavement_context": (r"\bbereavement\b", r"\bgrie(?:f|ving)\b", r"\bpassed away\b"),
    "illness_self_reported": (r"\b(?:ill|sick|fever|unwell)\b",),
    "interpersonal_stress": (r"\b(?:argument|interpersonal conflict|relationship conflict)\b",),
    "financial_stress": (r"\b(?:financial stress|money stress|cash pressure)\b",),
    "work_conflict": (r"\b(?:manager conflict|work conflict|workplace conflict)\b",),
    "acute_schedule_disruption": (r"\b(?:power outage|schedule disruption|unexpected shift)\b",),
}


def _frontmatter_and_body(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---\n"):
        return {}, text
    try:
        _, frontmatter, body = text.split("---", 2)
        metadata = yaml.safe_load(frontmatter) or {}
        return metadata if isinstance(metadata,dict) else {}, body
    except (ValueError, yaml.YAMLError):
        return {}, text


def _eligible_coaching_note(path: Path, vault: Path, metadata: dict[str, Any]) -> bool:
    relative = str(path.relative_to(vault)).replace("\\", "/")
    if metadata.get("coaching_scope") == "exclude":
        return False
    if metadata.get("coaching_scope") == "include":
        return True
    return relative.startswith("05 Evidence/") or relative.startswith("06 Reviews/")


def scan_coaching_context(vault: Path) -> list[dict[str, Any]]:
    """Extract allowlisted abstract labels locally without sending note prose."""
    records: list[dict[str, Any]] = []
    generated = re.compile(r"<!-- AHSAN_OS:START .*?-->.*?<!-- AHSAN_OS:END .*?-->", re.DOTALL)
    for path in vault.rglob("*.md"):
        relative = str(path.relative_to(vault)).replace("\\", "/")
        if relative.startswith(("07 Insights/Insight Inbox/", "90 System/", ".obsidian/")):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        metadata, body = _frontmatter_and_body(text)
        if not _eligible_coaching_note(path, vault, metadata):
            continue
        body = generated.sub("", body)
        timestamp_match = re.search(r"^##\s+(\d{4}-\d{2}-\d{2}T[^\s]+)", body, re.MULTILINE)
        occurred_at = metadata.get("occurred_at") or (timestamp_match.group(1) if timestamp_match else None)
        if not occurred_at:
            occurred_at = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()
        for factor_key, patterns in COACHING_PATTERNS.items():
            if not any(re.search(pattern, body, re.IGNORECASE) for pattern in patterns):
                continue
            evidence_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
            stable = hashlib.sha256(f"{relative}:{factor_key}:{evidence_hash}".encode("utf-8")).hexdigest()[:32]
            records.append(
                {
                    "record_type": "coaching_context",
                    "record_id": f"context-{stable}",
                    "revision": 1,
                    "payload": {
                        "factor_key": factor_key,
                        "intensity": "unknown",
                        "occurred_at": str(occurred_at),
                        "source_created_at": datetime.fromtimestamp(
                            max(path.stat().st_ctime, path.stat().st_mtime), tz=timezone.utc
                        ).isoformat(),
                        "evidence_hash": evidence_hash,
                        "confidence": 0.8,
                    },
                    "source_path": relative,
                }
            )
    return records


def _private_note_allowed(relative: str, metadata: dict[str, Any]) -> bool:
    """Return true only for user-authored material explicitly in scope."""
    normalized = relative.replace("\\", "/")
    if normalized.startswith(("90 System/", ".obsidian/", "05 Evidence/", "07 Insights/Insight Inbox/")):
        return False
    path_parts = {part.strip().lower() for part in normalized.split("/")}
    if path_parts.intersection({"clips", "clippings", "imported", "web clippings", "attachments"}):
        return False
    origin = str(metadata.get("origin", metadata.get("source", ""))).lower()
    if metadata.get("generated") is True or metadata.get("imported") is True:
        return False
    if any(marker in origin for marker in ("import", "clip", "web", "external", "generated")):
        return False
    if normalized.startswith(("04 Daily/", "06 Reviews/")):
        return True
    if normalized == "07 Insights/Behavioral Hypotheses.md":
        return True
    if metadata.get("coaching_scope") == "include" or metadata.get("private_recall") is True:
        return True
    if metadata.get("record_type") in {"hypothesis", "goal"} and metadata.get("sync_to_core") is True:
        return True
    return False


def scan_private_documents(vault: Path) -> list[dict[str, Any]]:
    """Collect user-authored note bodies for encrypted Core indexing.

    Generated Ahsan OS blocks are removed before the payload is sent.  The
    worker sends only this bounded record; Core encrypts it immediately and
    stores only keyed search tokens and a checksum.
    """
    records: list[dict[str, Any]] = []
    generated = re.compile(r"<!-- AHSAN_OS:START .*?-->.*?<!-- AHSAN_OS:END .*?-->", re.DOTALL)
    for path in vault.rglob("*.md"):
        relative = str(path.relative_to(vault)).replace("\\", "/")
        if relative.startswith(("90 System/Conflicts/",)):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        metadata, body = _frontmatter_and_body(text)
        if not _private_note_allowed(relative, metadata):
            continue
        body = generated.sub("", body).strip()
        if not body:
            continue
        checksum = hashlib.sha256(body.encode("utf-8")).hexdigest()
        stat = path.stat()
        # Explicit revisions win.  For ordinary journals, mtime-ns gives the
        # worker a monotonic revision without requiring frontmatter edits.
        revision = int(metadata.get("revision", metadata.get("private_recall_revision", stat.st_mtime_ns)))
        occurred_at = metadata.get("occurred_at")
        if not occurred_at:
            day_match = re.search(r"(\d{4}-\d{2}-\d{2})", relative)
            occurred_at = f"{day_match.group(1)}T12:00:00+00:00" if day_match else datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
        records.append(
            {
                "record_type": "private_document",
                "record_id": f"obsidian:{hashlib.sha256(relative.encode('utf-8')).hexdigest()[:32]}",
                "revision": max(1, revision),
                "payload": {
                    "content": body[:120_000],
                    "checksum": checksum,
                    "occurred_at": str(occurred_at),
                    "source_created_at": datetime.fromtimestamp(stat.st_ctime, tz=timezone.utc).isoformat(),
                    "document_type": "journal" if relative.startswith("04 Daily/") else "review" if relative.startswith("06 Reviews/") else "hypothesis",
                },
                "source_path": relative,
            }
        )
    return records
