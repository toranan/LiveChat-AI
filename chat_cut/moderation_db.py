from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from .models import ModerationEvent


SCHEMA = """
CREATE TABLE IF NOT EXISTS streamer_rules (
    streamer_id TEXT PRIMARY KEY,
    rules_text TEXT NOT NULL DEFAULT '',
    banned_words TEXT NOT NULL DEFAULT '',
    moderation_mode TEXT NOT NULL DEFAULT 'permissive',
    flag_threshold REAL NOT NULL DEFAULT 0.90,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS labeled_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    streamer_id TEXT NOT NULL,
    user_id TEXT,
    message TEXT NOT NULL,
    label INTEGER NOT NULL,
    source TEXT NOT NULL,
    ts REAL NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS prediction_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    streamer_id TEXT NOT NULL,
    user_id TEXT,
    message TEXT NOT NULL,
    tier TEXT NOT NULL,
    score REAL NOT NULL,
    decision TEXT NOT NULL,
    ts REAL NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS feedback_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    prediction_id INTEGER NOT NULL,
    actual_action TEXT NOT NULL,
    ts REAL NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS moderation_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    streamer_id TEXT NOT NULL,
    target_user_id TEXT NOT NULL,
    target_nickname TEXT,
    action TEXT NOT NULL,
    duration_sec INTEGER NOT NULL DEFAULT 0,
    ts REAL NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS raw_chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    streamer_id TEXT NOT NULL,
    user_id TEXT,
    message TEXT NOT NULL,
    ts REAL NOT NULL,
    label INTEGER,
    label_source TEXT,
    moderation_level TEXT,
    ai_label TEXT,
    ai_reason TEXT,
    ai_labeled_at TEXT,
    created_at TEXT NOT NULL,
    labeled_at TEXT
);

CREATE TABLE IF NOT EXISTS raw_chat_reviews (
    raw_id INTEGER PRIMARY KEY,
    categories TEXT NOT NULL,
    severity TEXT NOT NULL CHECK(severity IN ('none', 'low', 'medium', 'high')),
    confidence REAL NOT NULL CHECK(confidence >= 0.0 AND confidence <= 1.0),
    decision TEXT NOT NULL CHECK(decision IN ('normal', 'caution', 'block', 'hold')),
    reason TEXT NOT NULL,
    reviewer TEXT,
    reviewed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS broadcast_matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id TEXT NOT NULL UNIQUE,
    league_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    home_team TEXT NOT NULL,
    away_team TEXT NOT NULL,
    home_score INTEGER,
    away_score INTEGER,
    best_of INTEGER,
    start_at TEXT NOT NULL,
    window_end_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'naver_esports',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_lm_streamer ON labeled_messages(streamer_id, label);
CREATE INDEX IF NOT EXISTS idx_matches_start ON broadcast_matches(start_at);
CREATE INDEX IF NOT EXISTS idx_pred_streamer ON prediction_log(streamer_id, ts);
CREATE INDEX IF NOT EXISTS idx_pred_user ON prediction_log(streamer_id, user_id, ts);
CREATE INDEX IF NOT EXISTS idx_modlog_streamer ON moderation_log(streamer_id, ts);
CREATE INDEX IF NOT EXISTS idx_raw_chat_streamer ON raw_chat_messages(streamer_id, id);
CREATE INDEX IF NOT EXISTS idx_raw_chat_label ON raw_chat_messages(streamer_id, label);
CREATE INDEX IF NOT EXISTS idx_raw_review_decision ON raw_chat_reviews(decision);
CREATE INDEX IF NOT EXISTS idx_raw_review_severity ON raw_chat_reviews(severity);
"""


@contextmanager
def _connect(db_path: str | Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        # sqlite3.Connection's own context manager only commits/rolls back;
        # it does not close the underlying file descriptor.
        with conn:
            yield conn
    finally:
        conn.close()


def init_moderation_db(db_path: str | Path) -> None:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with _connect(db_path) as conn:
        conn.executescript(SCHEMA)
        _ensure_streamer_rule_columns(conn)
        _ensure_raw_chat_columns(conn)
        conn.commit()


def _ensure_streamer_rule_columns(conn: sqlite3.Connection) -> None:
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(streamer_rules)").fetchall()}
    for name, ddl in {
        "moderation_mode": "TEXT NOT NULL DEFAULT 'permissive'",
        "flag_threshold": "REAL NOT NULL DEFAULT 0.90",
    }.items():
        if name not in cols:
            conn.execute(f"ALTER TABLE streamer_rules ADD COLUMN {name} {ddl}")


def _ensure_raw_chat_columns(conn: sqlite3.Connection) -> None:
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(raw_chat_messages)").fetchall()}
    for name, ddl in {
        "moderation_level": "TEXT",
        "ai_label": "TEXT",
        "ai_reason": "TEXT",
        "ai_labeled_at": "TEXT",
        "match_id": "INTEGER",
    }.items():
        if name not in cols:
            conn.execute(f"ALTER TABLE raw_chat_messages ADD COLUMN {name} {ddl}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_raw_chat_match ON raw_chat_messages(match_id)")
    conn.execute(
        """
        UPDATE raw_chat_messages
        SET moderation_level = CASE label WHEN 0 THEN 'allow' WHEN 1 THEN 'block' END
        WHERE moderation_level IS NULL AND label IN (0, 1)
        """
    )


def upsert_streamer_rules(
    db_path: str | Path,
    streamer_id: str,
    rules_text: str,
    banned_words: list[str],
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    words = ",".join(w.strip() for w in banned_words if w.strip())
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO streamer_rules(streamer_id, rules_text, banned_words, updated_at)
            VALUES(?, ?, ?, ?)
            ON CONFLICT(streamer_id) DO UPDATE SET
                rules_text=excluded.rules_text,
                banned_words=excluded.banned_words,
                updated_at=excluded.updated_at
            """,
            (streamer_id, rules_text, words, now),
        )
        conn.commit()


def get_streamer_rules(
    db_path: str | Path,
    streamer_id: str,
) -> tuple[str, list[str]]:
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT rules_text, banned_words FROM streamer_rules WHERE streamer_id = ?",
            (streamer_id,),
        ).fetchone()
    if not row:
        return "", []
    words = [w for w in row["banned_words"].split(",") if w]
    return row["rules_text"], words


def get_streamer_moderation_policy(
    db_path: str | Path,
    streamer_id: str,
) -> tuple[str, float]:
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT moderation_mode, flag_threshold FROM streamer_rules WHERE streamer_id = ?",
            (streamer_id,),
        ).fetchone()
    if not row:
        return "permissive", 0.90
    mode = str(row["moderation_mode"] or "permissive")
    threshold = float(row["flag_threshold"] or 0.90)
    if mode in {"lenient", "balanced"}:
        return "permissive", 0.90
    if mode == "strict":
        return "clean", 0.70
    return mode, threshold


def set_streamer_moderation_policy(
    db_path: str | Path,
    streamer_id: str,
    moderation_mode: str,
    flag_threshold: float,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO streamer_rules(
                streamer_id, moderation_mode, flag_threshold, updated_at
            )
            VALUES(?, ?, ?, ?)
            ON CONFLICT(streamer_id) DO UPDATE SET
                moderation_mode = excluded.moderation_mode,
                flag_threshold = excluded.flag_threshold,
                updated_at = excluded.updated_at
            """,
            (streamer_id, moderation_mode, flag_threshold, now),
        )
        conn.commit()


def log_prediction(
    db_path: str | Path,
    streamer_id: str,
    user_id: str | None,
    message: str,
    tier: str,
    score: float,
    decision: str,
    ts: float,
) -> int:
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO prediction_log(streamer_id, user_id, message, tier, score, decision, ts, created_at)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (streamer_id, user_id, message, tier, score, decision, ts, now),
        )
        conn.commit()
        return int(cur.lastrowid)


def insert_raw_chat_message(
    db_path: str | Path,
    streamer_id: str,
    user_id: str | None,
    message: str,
    ts: float,
) -> int:
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO raw_chat_messages(streamer_id, user_id, message, ts, created_at)
            VALUES(?, ?, ?, ?, ?)
            """,
            (streamer_id, user_id, message, ts, now),
        )
        conn.commit()
        return int(cur.lastrowid)


def get_raw_chat_message(db_path: str | Path, raw_id: int) -> dict | None:
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT
                id, streamer_id, user_id, message, ts, label, label_source,
                moderation_level, ai_label, ai_reason, ai_labeled_at, created_at, labeled_at
            FROM raw_chat_messages
            WHERE id = ?
            """,
            (raw_id,),
        ).fetchone()
    return dict(row) if row else None


def get_raw_chat_review(db_path: str | Path, raw_id: int) -> dict | None:
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT raw_id, categories, severity, confidence, decision,
                   reason, reviewer, reviewed_at
            FROM raw_chat_reviews
            WHERE raw_id = ?
            """,
            (raw_id,),
        ).fetchone()
    return dict(row) if row else None


def upsert_raw_chat_review(
    db_path: str | Path,
    raw_id: int,
    categories: list[str],
    severity: str,
    confidence: float,
    decision: str,
    reason: str,
    reviewer: str,
) -> None:
    if severity not in {"none", "low", "medium", "high"}:
        raise ValueError("invalid review severity")
    if decision not in {"normal", "caution", "block", "hold"}:
        raise ValueError("invalid review decision")
    now = datetime.now(timezone.utc).isoformat()
    category_json = json.dumps(categories, ensure_ascii=False)
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO raw_chat_reviews(
                raw_id, categories, severity, confidence, decision,
                reason, reviewer, reviewed_at
            )
            VALUES(?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(raw_id) DO UPDATE SET
                categories = excluded.categories,
                severity = excluded.severity,
                confidence = excluded.confidence,
                decision = excluded.decision,
                reason = excluded.reason,
                reviewer = excluded.reviewer,
                reviewed_at = excluded.reviewed_at
            """,
            (
                raw_id,
                category_json,
                severity,
                max(0.0, min(1.0, confidence)),
                decision,
                reason,
                reviewer,
                now,
            ),
        )
        conn.commit()


def mark_raw_chat_labeled(
    db_path: str | Path,
    raw_id: int,
    label: int,
    label_source: str,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    moderation_level = "block" if label == 1 else "allow"
    with _connect(db_path) as conn:
        conn.execute(
            """
            UPDATE raw_chat_messages
            SET label = ?, label_source = ?, moderation_level = ?, labeled_at = ?
            WHERE id = ?
            """,
            (label, label_source, moderation_level, now, raw_id),
        )
        conn.commit()


def mark_raw_chat_operator_block(
    db_path: str | Path,
    streamer_id: str,
    user_id: str | None,
    message: str,
    ts: float,
    action: str,
) -> int | None:
    """Synchronize an operator-moderated message into the RAW training source."""
    if action not in {"kick", "mute"}:
        raise ValueError("operator action must be kick or mute")
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT id
            FROM raw_chat_messages
            WHERE streamer_id = ?
              AND COALESCE(user_id, '') = COALESCE(?, '')
              AND message = ?
              AND ts = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (streamer_id, user_id, message, ts),
        ).fetchone()
        if row is None:
            return None
        raw_id = int(row["id"])
        conn.execute(
            """
            UPDATE raw_chat_messages
            SET label = 1,
                label_source = ?,
                moderation_level = 'block',
                labeled_at = ?
            WHERE id = ?
            """,
            (f"operator_{action}", now, raw_id),
        )
        conn.commit()
        return raw_id


def mark_raw_chat_caution(
    db_path: str | Path,
    raw_id: int,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path) as conn:
        conn.execute(
            """
            UPDATE raw_chat_messages
            SET label = NULL,
                label_source = 'manual_caution',
                moderation_level = 'caution',
                labeled_at = ?
            WHERE id = ?
            """,
            (now, raw_id),
        )
        conn.commit()


def mark_raw_chat_ai_labeled(
    db_path: str | Path,
    raw_id: int,
    ai_label: str,
    ai_reason: str,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path) as conn:
        conn.execute(
            """
            UPDATE raw_chat_messages
            SET ai_label = ?, ai_reason = ?, ai_labeled_at = ?
            WHERE id = ?
            """,
            (ai_label, ai_reason, now, raw_id),
        )
        conn.commit()


def get_recent_predictions(
    db_path: str | Path,
    streamer_id: str,
    user_id: str,
    since_ts: float,
) -> list[dict]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, message, decision, score, tier
            FROM prediction_log
            WHERE streamer_id = ? AND user_id = ? AND ts >= ?
            ORDER BY ts DESC
            """,
            (streamer_id, user_id, since_ts),
        ).fetchall()
    return [dict(r) for r in rows]


def log_feedback(
    db_path: str | Path,
    prediction_id: int,
    actual_action: str,
    ts: float,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path) as conn:
        conn.execute(
            "INSERT INTO feedback_log(prediction_id, actual_action, ts, created_at) VALUES(?, ?, ?, ?)",
            (prediction_id, actual_action, ts, now),
        )
        conn.commit()


def get_banned_examples(
    db_path: str | Path,
    streamer_id: str,
    limit: int = 20,
) -> list[str]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT message FROM labeled_messages
            WHERE streamer_id = ? AND label = 1
            ORDER BY ts DESC LIMIT ?
            """,
            (streamer_id, limit),
        ).fetchall()
    return [r["message"] for r in rows]


def insert_labeled_message(
    db_path: str | Path,
    streamer_id: str,
    user_id: str | None,
    message: str,
    label: int,
    source: str,
    ts: float,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO labeled_messages(streamer_id, user_id, message, label, source, ts, created_at)
            VALUES(?, ?, ?, ?, ?, ?, ?)
            """,
            (streamer_id, user_id, message, label, source, ts, now),
        )
        conn.commit()


def insert_labeled_message_once(
    db_path: str | Path,
    streamer_id: str,
    user_id: str | None,
    message: str,
    label: int,
    source: str,
    ts: float,
) -> bool:
    if labeled_message_exists(db_path, streamer_id, user_id, message, label, source):
        return False
    insert_labeled_message(db_path, streamer_id, user_id, message, label, source, ts)
    return True


def labeled_message_exists(
    db_path: str | Path,
    streamer_id: str,
    user_id: str | None,
    message: str,
    label: int,
    source: str,
) -> bool:
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT 1 FROM labeled_messages
            WHERE streamer_id = ?
              AND COALESCE(user_id, '') = COALESCE(?, '')
              AND message = ?
              AND label = ?
              AND source = ?
            LIMIT 1
            """,
            (streamer_id, user_id, message, label, source),
        ).fetchone()
    return row is not None


def insert_moderation_event(
    db_path: str | Path,
    streamer_id: str,
    event: ModerationEvent,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO moderation_log(streamer_id, target_user_id, target_nickname, action, duration_sec, ts, created_at)
            VALUES(?, ?, ?, ?, ?, ?, ?)
            """,
            (
                streamer_id,
                event.target_user_id,
                event.target_nickname,
                event.action,
                event.duration_sec,
                event.timestamp,
                now,
            ),
        )
        conn.commit()


def get_training_data(
    db_path: str | Path,
    streamer_id: str,
) -> tuple[list[str], list[int]]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT message, label FROM labeled_messages WHERE streamer_id = ? ORDER BY ts ASC",
            (streamer_id,),
        ).fetchall()
    messages = [row["message"] for row in rows]
    labels = [row["label"] for row in rows]
    return messages, labels


def get_training_rows(
    db_path: str | Path,
    streamer_id: str,
) -> list[dict]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, user_id, message, label, source, ts, created_at
            FROM labeled_messages
            WHERE streamer_id = ?
            ORDER BY ts ASC, id ASC
            """,
            (streamer_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def count_labels(db_path: str | Path, streamer_id: str) -> dict[int, int]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT label, COUNT(*) as cnt FROM labeled_messages WHERE streamer_id = ? GROUP BY label",
            (streamer_id,),
        ).fetchall()
    return {row["label"]: row["cnt"] for row in rows}
