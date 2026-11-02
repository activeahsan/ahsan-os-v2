from pathlib import Path

import pytest

from integrations.chatgpt import obsidian_mcp


def test_mcp_save_returns_exact_text_and_can_search(tmp_path, monkeypatch):
    monkeypatch.setattr(obsidian_mcp, "vault", tmp_path)
    result = obsidian_mcp.save_to_obsidian("Remember the CA revision plan.")
    assert result["saved"] is True
    assert result["content"] == "Remember the CA revision plan."
    assert (tmp_path / result["path"]).read_text(encoding="utf-8").endswith(
        "Remember the CA revision plan.\n"
    )
    assert obsidian_mcp.save_to_obsidian("Remember the CA revision plan.")["path"] == result["path"]
    assert obsidian_mcp.search_obsidian("CA revision")["count"] == 1


def test_mcp_read_is_restricted_to_vault(tmp_path, monkeypatch):
    monkeypatch.setattr(obsidian_mcp, "vault", tmp_path)
    with pytest.raises(ValueError):
        obsidian_mcp.read_obsidian_note("../private.md")
    with pytest.raises(ValueError):
        obsidian_mcp.read_obsidian_note(str(Path(tmp_path) / "outside.md"))
