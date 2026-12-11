#!/usr/bin/env python3
"""Restore non-normal review rows accidentally included in a safe-only bulk pass."""

from __future__ import annotations

import sqlite3
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"
STREAMER_ID = "aflol"
SAFE_SOURCE = "codex_direct_safe_ok"
GLOBAL_SAFE_SOURCE = f"{SAFE_SOURCE}:{STREAMER_ID}"


def main() -> None:
    conn = sqlite3.connect(DB, timeout=60)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            """
            SELECT m.id, m.user_id, m.message
            FROM raw_chat_reviews r
            JOIN raw_chat_messages m ON m.id = r.raw_id
            WHERE r.decision IN ('hold', 'caution') AND m.moderation_level = 'allow'
            """
        ).fetchall()
        removed_labels = 0
        restored_rows = 0
        for row in rows:
            raw_id = int(row["id"])
            user_id = row["user_id"]
            message = str(row["message"])
            restored_rows += conn.execute(
                """
                UPDATE raw_chat_messages
                SET label = NULL, label_source = NULL, moderation_level = NULL, labeled_at = NULL
                WHERE id = ? AND moderation_level = 'allow'
                """,
                (raw_id,),
            ).rowcount
            removed_labels += conn.execute(
                """
                DELETE FROM labeled_messages
                WHERE label = 0
                  AND message = ?
                  AND COALESCE(user_id, '') = COALESCE(?, '')
                  AND (
                    (streamer_id = ? AND source = ?)
                    OR (streamer_id = 'global' AND source = ?)
                  )
                """,
                (message, user_id, STREAMER_ID, SAFE_SOURCE, GLOBAL_SAFE_SOURCE),
            ).rowcount
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    print({"restored_non_normal_review_rows": restored_rows, "removed_safe_training_labels": removed_labels})


if __name__ == "__main__":
    main()
