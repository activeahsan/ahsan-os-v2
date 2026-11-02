from datetime import datetime, timedelta, timezone

from conversation_state import (
    SleepState,
    classify_sleep_message,
    current_sleep_state,
    immediate_sleep_reply,
    remove_redundant_sleep_question,
)


def test_no_sleep_then_going_to_sleep_is_acknowledged_without_question():
    prior = SleepState("no_sleep")
    text = "Bro I did not sleep last night, and now im sleeping."
    assert classify_sleep_message(text) == "going_to_sleep"
    reply = immediate_sleep_reply(text, prior)
    assert "haven't slept" in reply
    assert "?" not in reply


def test_recent_sleep_state_respects_wake_and_expiry(monkeypatch):
    now = datetime(2026, 10, 5, 15, tzinfo=timezone.utc)
    messages = [
        {"timestamp": (now - timedelta(hours=3)).isoformat(), "content": "I didn't sleep at all."},
        {"timestamp": (now - timedelta(hours=2)).isoformat(), "content": "Now I'm sleeping."},
    ]
    monkeypatch.setattr("conversation_state.recent_user_messages", lambda **kwargs: messages)
    assert current_sleep_state(now).status == "going_to_sleep"
    messages.append({"timestamp": (now - timedelta(minutes=5)).isoformat(), "content": "I just woke up."})
    assert current_sleep_state(now).status == "awake"


def test_redundant_sleep_question_is_removed():
    state = SleepState("going_to_sleep")
    answer = "Got it, rest now. How was your sleep? We can talk when you wake."
    result = remove_redundant_sleep_question(answer, state)
    assert "How was your sleep?" not in result
    assert "rest now" in result
