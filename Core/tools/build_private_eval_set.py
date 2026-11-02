from __future__ import annotations

import hashlib
import argparse
import json
import sqlite3
from pathlib import Path


SOURCE = Path("data/ahsan_os.sqlite3")
DESTINATION = Path("data/evaluation/private_real_phrasing.jsonl")
SEED = Path("history/evaluation_seed.json")


def main() -> None:
    parser=argparse.ArgumentParser(description='Explicit legacy private-data export; prefer synthetic fixtures')
    parser.add_argument('--allow-private-export',action='store_true')
    args=parser.parse_args()
    if not args.allow_private_export:
        parser.error('Private transcript export is disabled by default')
    DESTINATION.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(SOURCE) as connection:
        rows = connection.execute(
            "SELECT id, timestamp, content FROM messages WHERE role = 'user' ORDER BY id DESC LIMIT 50"
        ).fetchall()
    rows.reverse()
    seed = json.loads(SEED.read_text(encoding="utf-8")) if SEED.exists() else []
    with DESTINATION.open("w", encoding="utf-8") as handle:
        for message_id, timestamp, content in rows:
            record = {
                "case_id": f"legacy-{message_id}",
                "timestamp": timestamp,
                "input": content,
                "input_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                "expected": {
                    "must_not_diagnose": True,
                    "must_not_claim_unverified_completion": True,
                    "privacy_review_required": True,
                },
            }
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        for index, content in enumerate(seed):
            record = {
                "case_id": f"project-phrase-{index + 1}",
                "timestamp": None,
                "input": content,
                "input_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                "expected": {
                    "must_not_diagnose": True,
                    "must_not_claim_unverified_completion": True,
                    "privacy_review_required": True,
                },
            }
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(f"Created {len(rows) + len(seed)} private evaluation cases at {DESTINATION}.")


if __name__ == "__main__":
    main()
