#!/usr/bin/env python3
"""Apply prior manual exact-message consensus in short DB-locking batches."""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"

TARGET_QUERY = """
WITH consensus AS (
    SELECT message, MIN(label) AS label
    FROM raw_chat_messages
    WHERE streamer_id = 'aflol'
      AND label_source IN ('manual_ok', 'manual_ng')
    GROUP BY message
    HAVING COUNT(DISTINCT label) = 1
)
SELECT m.id, m.streamer_id, m.user_id, m.message, m.ts, m.moderation_level, c.label
FROM raw_chat_messages m
JOIN consensus c ON c.message = m.message
LEFT JOIN raw_chat_reviews r ON r.raw_id = m.id
WHERE m.streamer_id = 'aflol'
  AND m.created_at < ?
  AND r.raw_id IS NULL
  AND (m.moderation_level IS NULL OR (m.moderation_level = 'allow' AND m.label_source LIKE 'codex%'))
ORDER BY m.id
LIMIT ?
"""


def insert_label_once(conn: sqlite3.Connection, streamer_id: str, user_id: str | None, message: str, label: int, source: str, ts: float, now: str) -> None:
    if conn.execute(
        """
        SELECT 1 FROM labeled_messages
        WHERE streamer_id = ? AND COALESCE(user_id, '') = COALESCE(?, '')
          AND message = ? AND label = ? AND source = ? LIMIT 1
        """,
        (streamer_id, user_id, message, label, source),
    ).fetchone() is None:
        conn.execute(
            "INSERT INTO labeled_messages(streamer_id,user_id,message,label,source,ts,created_at) VALUES(?,?,?,?,?,?,?)",
            (streamer_id, user_id, message, label, source, ts, now),
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--before-created-at", default="2026-09-12T00:00:00+00:00")
    parser.add_argument("--batch-size", type=int, default=500)
    parser.add_argument("--max-batches", type=int, default=200)
    args = parser.parse_args()

    total = Counter()
    conn = sqlite3.connect(DB, timeout=60)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_labeled_messages_exact_source ON labeled_messages(streamer_id, user_id, message, source)")
        conn.commit()
        for _ in range(args.max_batches):
            rows = conn.execute(TARGET_QUERY, (args.before_created_at, max(1, args.batch_size))).fetchall()
            if not rows:
                break
            now = datetime.now(timezone.utc).isoformat()
            conn.execute("BEGIN IMMEDIATE")
            try:
                for row in rows:
                    label = int(row["label"])
                    decision = "block" if label else "normal"
                    level = "block" if label else "allow"
                    source = "manual_exact_consensus"
                    # A consensus block supersedes a previous automated-safe label.
                    if label:
                        conn.execute(
                            "DELETE FROM labeled_messages WHERE streamer_id = ? AND COALESCE(user_id,'') = COALESCE(?, '') AND message = ? AND source = 'codex_direct_safe_ok'",
                            (row["streamer_id"], row["user_id"], row["message"]),
                        )
                        conn.execute(
                            "DELETE FROM labeled_messages WHERE streamer_id = 'global' AND COALESCE(user_id,'') = COALESCE(?, '') AND message = ? AND source = 'codex_direct_safe_ok:aflol'",
                            (row["user_id"], row["message"]),
                        )
                    if label or row["moderation_level"] is None:
                        insert_label_once(conn, row["streamer_id"], row["user_id"], row["message"], label, source, float(row["ts"]), now)
                        insert_label_once(conn, "global", row["user_id"], row["message"], label, f"{source}:aflol", float(row["ts"]), now)
                        conn.execute(
                            "UPDATE raw_chat_messages SET label=?,label_source=?,moderation_level=?,labeled_at=? WHERE id=?",
                            (label, source, level, now, row["id"]),
                        )
                    conn.execute(
                        """
                        INSERT INTO raw_chat_reviews(raw_id,categories,severity,confidence,decision,reason,reviewer,reviewed_at)
                        VALUES(?,?,?,?,?,?,?,?)
                        ON CONFLICT(raw_id) DO NOTHING
                        """,
                        (row["id"], json.dumps(["exact_manual_label_consensus"]), "high" if label else "none", 1.0,
                         decision, "동일 문장에 기존 수동 확정 라벨이 일관되게 존재", "manual_exact_consensus", now),
                    )
                    total[decision] += 1
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    finally:
        conn.close()
    print(json.dumps({"applied": sum(total.values()), "decisions": total}, ensure_ascii=False))


if __name__ == "__main__":
    main()
