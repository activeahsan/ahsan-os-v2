"""Explicit, idempotent note writes and grounded vault recall for the local bot."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path


SAVE_PATTERN = re.compile(
    r"^\s*(?:please\s+)?(?:save|put|add)\s+(?:this\s+)?(?:in|to|into)\s+obsidian\s*[:,-]?\s*(.+)$",
    re.IGNORECASE | re.DOTALL,
)
SAVE_SUFFIX_PATTERN = re.compile(
    r"^\s*(?:please\s+)?(?:save|put|add)\s+(.+?)\s+(?:in|to|into)\s+obsidian\s*[.!]?\s*$",
    re.IGNORECASE | re.DOTALL,
)


def requested_save(text: str) -> str | None:
    for pattern in (SAVE_PATTERN, SAVE_SUFFIX_PATTERN):
        match = pattern.fullmatch(text)
        if match:
            content = match.group(1).strip()
            return content if content else None
    return None


def save_note(vault: Path, text: str, *, source: str, source_id: str, now: datetime) -> tuple[Path, str]:
    content = text.strip()
    if not content:
        raise ValueError("There is no note text to save.")
    if len(content) > 20000:
        raise ValueError("That note is too long; keep it under 20,000 characters.")
    safe_source = re.sub(r"[^A-Za-z0-9_-]", "_", source)[:40]
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", source_id)[:80]
    relative = Path("98 Inbox") / "ChatGPT Saves" / now.strftime("%Y") / now.strftime("%m") / f"{now:%Y-%m-%d}-{safe_source}-{safe_id}.md"
    path = vault / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        existing = path.read_text(encoding="utf-8")
        saved = existing.split("\n\n", 1)[1].rstrip("\n") if "\n\n" in existing else existing
        if saved != content:
            raise ValueError("This message ID already saved different text; the existing note was preserved.")
        return relative, saved
    path.write_text(f"# Saved from {source}\n\n{content}\n", encoding="utf-8")
    return relative, content


def recall_notes(vault: Path, query: str, *, limit: int = 5) -> list[tuple[Path, str]]:
    tokens = {token.lower() for token in re.findall(r"[A-Za-z0-9_'-]{3,}", query)}
    if not tokens:
        return []
    matches: list[tuple[int, Path, str]] = []
    for path in vault.rglob("*.md"):
        relative = path.relative_to(vault)
        if relative.parts[0] in {"99 System", "90 System", "Templates"} or ".obsidian" in relative.parts:
            continue
        try:
            note = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lower = note.lower()
        score = sum(min(5, lower.count(token)) for token in tokens)
        if score == 0:
            continue
        positions = [lower.find(token) for token in tokens if token in lower]
        start = max(0, min(positions) - 100)
        excerpt = note[start : start + 550].strip()
        excerpt = re.sub(r"<!-- AHSAN_OS:(?:START|END) [^>]+ -->", "", excerpt).strip()
        matches.append((score, relative, excerpt))
    matches.sort(key=lambda item: (-item[0], str(item[1])))
    return [(relative, excerpt) for _, relative, excerpt in matches[:limit]]


def format_recall(matches: list[tuple[Path, str]], *, max_chars: int = 3800) -> str:
    if not matches:
        return "I couldn't find a matching Obsidian note. Try a name, topic, or phrase from it."
    lines = ["I found these in Obsidian:"]
    for path, excerpt in matches:
        candidate = f"\n{path.as_posix()}\n{excerpt}"
        if len("\n".join(lines)) + len(candidate) > max_chars:
            break
        lines.append(candidate)
    return "\n".join(lines)
