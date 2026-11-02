from datetime import datetime, timezone

import pytest

from vault_actions import format_recall, recall_notes, requested_save, save_note


def test_save_is_exact_and_idempotent(tmp_path):
    now = datetime(2026, 10, 5, 13, 30, tzinfo=timezone.utc)
    relative, saved = save_note(tmp_path, "Remember the CA exam deadline.", source="Telegram", source_id="42", now=now)
    assert saved == "Remember the CA exam deadline."
    assert (tmp_path / relative).is_file()
    assert save_note(tmp_path, saved, source="Telegram", source_id="42", now=now) == (relative, saved)
    with pytest.raises(ValueError):
        save_note(tmp_path, "Different content", source="Telegram", source_id="42", now=now)


def test_explicit_save_detection_and_recall(tmp_path):
    assert requested_save("Save this in Obsidian: The new CA exam date is June 8") == "The new CA exam date is June 8"
    assert requested_save("Please save the new CA exam date to Obsidian") == "the new CA exam date"
    assert requested_save("Did you save this already?") is None
    save_note(tmp_path, "The new CA exam date is June 8", source="Telegram", source_id="43", now=datetime.now(timezone.utc))
    matches = recall_notes(tmp_path, "CA exam date")
    assert matches
    assert "June 8" in format_recall(matches)
    assert "ChatGPT Saves" in format_recall(matches)
