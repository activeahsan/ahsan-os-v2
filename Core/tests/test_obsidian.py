from pathlib import Path

from ahsan_os.obsidian import materialize_event, parse_marked_note, update_generated_section


def test_generated_section_preserves_human_prose(tmp_path):
    path = tmp_path / "note.md"
    path.write_text("# Note\n\nHuman prose before.\n", encoding="utf-8")
    update_generated_section(path, "metrics", "- sleep: 7h")
    update_generated_section(path, "metrics", "- sleep: 8h")
    text = path.read_text(encoding="utf-8")
    assert "Human prose before." in text
    assert "sleep: 7h" not in text
    assert text.count("AHSAN_OS:START metrics") == 1
    assert "sleep: 8h" in text


def test_only_explicitly_marked_notes_write_back(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    unmarked = vault / "unmarked.md"
    unmarked.write_text("# ordinary prose", encoding="utf-8")
    assert parse_marked_note(unmarked, vault) is None
    marked = vault / "hypothesis.md"
    marked.write_text(
        "---\nsync_to_core: true\nrecord_type: hypothesis\nrecord_id: sleep-calls\nrevision: 1\n---\nSleep may affect call output.\n",
        encoding="utf-8",
    )
    record = parse_marked_note(marked, vault)
    assert record["record_id"] == "sleep-calls"
    assert "Sleep may affect" in record["payload"]["body"]


def test_unmarked_template_frontmatter_is_ignored(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    template = vault / "template.md"
    template.write_text(
        "---\ncreated: {{date}}\ntags: [daily]\n---\n# Daily template\n",
        encoding="utf-8",
    )
    assert parse_marked_note(template, vault) is None


def test_health_event_materializes_safe_metric_values(tmp_path):
    vault = tmp_path / "vault"
    event = {
        "event_id": "event-health-1",
        "event_type": "health.daily_aggregates",
        "operational_date": "2026-10-01",
        "source": "pulshealth",
        "confidence": 1.0,
        "payload": {
            "safe_summary": "Approved health aggregates received.",
            "metrics": [
                {"name": "time_in_bed", "value": 7.5, "unit": "hours"},
                {
                    "name": "in_bed_start",
                    "value": "2026-09-30T20:00:00+00:00",
                    "unit": "iso8601",
                },
            ],
        },
    }

    paths = materialize_event(vault, event)
    text = paths[0].read_text(encoding="utf-8")
    assert "**Time In Bed:** `7.5 hours`" in text
    assert "**In Bed Start:** `2026-09-30T20:00:00+00:00`" in text
    assert "pulshealth · Confidence: 1.0" in text
