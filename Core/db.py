import sqlite3
from pathlib import Path
from datetime import datetime, timezone

DB_PATH = Path("data") / "ahsan_os.sqlite3"

def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL
            )
            """
        )
        conn.commit()

def add_message(role: str, content: str):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT INTO messages(timestamp, role, content) VALUES (?, ?, ?)",
            (datetime.now(timezone.utc).isoformat(), role, content),
        )
        conn.commit()

def recent_messages(limit: int = 16):
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            "SELECT timestamp, role, content FROM messages ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    rows.reverse()
    return [{"timestamp": timestamp, "role": role, "content": content} for timestamp, role, content in rows]


def recent_user_messages(*, since_utc: datetime, limit: int = 100):
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            "SELECT timestamp, content FROM messages "
            "WHERE role = 'user' AND timestamp >= ? ORDER BY id DESC LIMIT ?",
            (since_utc.isoformat(), limit),
        ).fetchall()
    rows.reverse()
    return [{"timestamp": timestamp, "content": content} for timestamp, content in rows]
