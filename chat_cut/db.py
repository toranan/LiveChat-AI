from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .models import ChatEvent, HighlightEvent


SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    message TEXT NOT NULL,
    user_id TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS highlights (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_ts REAL NOT NULL,
    score REAL NOT NULL,
    window_sec INTEGER NOT NULL,
    threshold REAL NOT NULL,
    detected_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new'
);

CREATE INDEX IF NOT EXISTS idx_chat_events_ts ON chat_events(ts);
CREATE INDEX IF NOT EXISTS idx_highlights_status ON highlights(status);
"""


def _connect(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: str | Path) -> None:
    with _connect(db_path) as conn:
        conn.executescript(SCHEMA)
        conn.commit()


def insert_chat_event(db_path: str | Path, event: ChatEvent) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path) as conn:
        conn.execute(
            "INSERT INTO chat_events(ts, message, user_id, created_at) VALUES(?, ?, ?, ?)",
            (event.timestamp, event.message, event.user_id, now),
        )
        conn.commit()


def insert_highlight(db_path: str | Path, highlight: HighlightEvent) -> int:
    with _connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO highlights(event_ts, score, window_sec, threshold, detected_at, status)
            VALUES(?, ?, ?, ?, ?, 'new')
            """,
            (
                highlight.event_ts,
                highlight.score,
                highlight.window_sec,
                highlight.threshold,
                highlight.detected_at.isoformat(),
            ),
        )
        conn.commit()
        return int(cur.lastrowid)


def list_highlights(
    db_path: str | Path,
    status: str | None = None,
    limit: int = 100,
) -> list[dict]:
    sql = "SELECT * FROM highlights"
    params: tuple[object, ...]
    if status:
        sql += " WHERE status = ?"
        params = (status,)
    else:
        params = ()
    sql += " ORDER BY event_ts ASC LIMIT ?"
    params += (limit,)

    with _connect(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]


def update_highlight_status(db_path: str | Path, highlight_id: int, status: str) -> None:
    with _connect(db_path) as conn:
        conn.execute("UPDATE highlights SET status = ? WHERE id = ?", (status, highlight_id))
        conn.commit()
