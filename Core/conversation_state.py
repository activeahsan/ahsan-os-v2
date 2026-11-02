"""Small local state checks that prevent obviously repetitive bot questions."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable

from db import recent_user_messages


GOING_TO_SLEEP = re.compile(
    r"\b(?:i(?:'m|m| am)?\s+(?:going|gonna|about)\s+to\s+(?:go\s+to\s+)?sleep|"
    r"i(?:'m|m| am)\s+sleeping\s+now|"
    r"now\s+i(?:'m|m| am)\s+sleeping|"
    r"i(?:'m|m| am)\s+(?:going|heading)\s+to\s+bed|"
    r"(?:going|gonna|about)\s+to\s+sleep\s+now|"
    r"(?:off|about)\s+to\s+sleep|"
    r"(?:going|heading)\s+to\s+sleep)\b",
    re.IGNORECASE,
)
NO_SLEEP = re.compile(
    r"\b(?:i\s+(?:did\s+not|didi\s+not|didn't)\s+(?:get\s+any\s+)?sleep|"
    r"i\s+(?:couldn't|could\s+not)\s+sleep|"
    r"i\s+haven't\s+slept|i\s+have\s+not\s+slept|"
    r"zero\s+sleep|no\s+sleep\s+(?:at\s+all|last\s+night))\b",
    re.IGNORECASE,
)
WOKE_UP = re.compile(
    r"\b(?:i\s+(?:just\s+)?woke\s+up|i(?:'m| am)\s+awake\s+now|"
    r"i\s+got\s+up\s+(?:now|today)|i\s+slept\s+(?:for\s+)?\d+)\b",
    re.IGNORECASE,
)
SLEEP_QUESTION = re.compile(
    r"\b(?:how\s+(?:was|did|much|long)\s+(?:your\s+)?sleep|"
    r"did\s+you\s+sleep|how\s+many\s+hours\s+did\s+you\s+sleep|"
    r"tell\s+me\s+(?:about\s+)?your\s+sleep)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SleepState:
    status: str
    observed_at: datetime | None = None
    evidence: str | None = None


def classify_sleep_message(text: str) -> str | None:
    if GOING_TO_SLEEP.search(text) and not text.strip().endswith("?"):
        return "going_to_sleep"
    if WOKE_UP.search(text):
        return "awake"
    if NO_SLEEP.search(text):
        return "no_sleep"
    return None


def current_sleep_state(now: datetime | None = None) -> SleepState:
    now = now or datetime.now(timezone.utc)
    messages = recent_user_messages(since_utc=now - timedelta(hours=24), limit=100)
    return state_from_messages(messages, now)


def state_from_messages(messages: Iterable[dict[str, object]], now: datetime | None = None) -> SleepState:
    now = now or datetime.now(timezone.utc)
    for message in sorted(messages, key=lambda item: str(item["timestamp"]), reverse=True):
        kind = classify_sleep_message(message["content"])
        if kind is None:
            continue
        observed_at = message["timestamp"]
        if isinstance(observed_at, str):
            observed_at = datetime.fromisoformat(observed_at)
        if not isinstance(observed_at, datetime):
            continue
        if observed_at.tzinfo is None:
            observed_at = observed_at.replace(tzinfo=timezone.utc)
        age = now - observed_at
        if kind == "going_to_sleep" and age <= timedelta(hours=12):
            return SleepState(kind, observed_at, message["content"][:200])
        if kind == "no_sleep" and age <= timedelta(hours=18):
            return SleepState(kind, observed_at, message["content"][:200])
        if kind == "awake":
            return SleepState(kind, observed_at, message["content"][:200])
        break
    return SleepState("unknown")


def immediate_sleep_reply(text: str, prior_state: SleepState) -> str | None:
    if classify_sleep_message(text) != "going_to_sleep":
        return None
    if NO_SLEEP.search(text) or prior_state.status == "no_sleep":
        return "Got it—you haven't slept and you're going to sleep now. Rest. We can pick this up when you wake."
    return "Got it. Go rest; we can pick this up when you wake."


def sleep_context_for_prompt(state: SleepState) -> str:
    if state.status == "going_to_sleep":
        return "Ahsan recently said he was going to sleep. Do not ask how he slept or send a check-in until he says he woke up."
    if state.status == "no_sleep":
        return "Ahsan recently said he had not slept. Do not ask how his sleep was; acknowledge the known fact if relevant."
    if state.status == "awake":
        return "Ahsan recently said he woke up. Do not assume how many hours he slept unless he gave a duration."
    return "No reliable recent sleep state is known. Do not infer sleep quality from productivity."


def remove_redundant_sleep_question(answer: str, state: SleepState) -> str:
    if state.status not in {"going_to_sleep", "no_sleep"} or not SLEEP_QUESTION.search(answer):
        return answer
    sentences = re.split(r"(?<=[.!?])\s+", answer)
    kept = [sentence for sentence in sentences if not SLEEP_QUESTION.search(sentence)]
    result = " ".join(kept).strip()
    if result:
        return result
    return "Got it. I remember what you said about sleep; we can pick this up when you're ready."
