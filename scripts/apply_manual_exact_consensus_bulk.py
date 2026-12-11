#!/usr/bin/env python3
"""Fast exact-consensus triage from pre-existing manual OK/NG labels."""

from __future__ import annotations

import json
import sqlite3
import argparse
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
SELECT m.id, m.streamer_id, m.user_id, m.message, m.ts, c.label
FROM raw_chat_messages m
JOIN consensus c ON c.message = m.message
LEFT JOIN raw_chat_reviews r ON r.raw_id = m.id
WHERE m.streamer_id = 'aflol'
  AND m.created_at < ?
  AND r.raw_id IS NULL
  AND (
        m.moderation_level IS NULL
        OR (m.moderation_level = 'allow' AND m.label_source LIKE 'codex%')
      )
"""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--before-created-at",
        default="9999-12-31T00:00:00+00:00",
        help="Exclusive UTC created_at cutoff; use 2026-09-12 to leave that day untouched.",
    )
    args = parser.parse_args()
    now = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(DB, timeout=120)
    try:
        conn.execute("BEGIN IMMEDIATE")
        # This makes the exact raw-label cleanup below fast enough for a large pass.
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_labeled_messages_exact_source "
            "ON labeled_messages(streamer_id, user_id, message, source)"
        )
        conn.execute("CREATE TEMP TABLE target_consensus (id INTEGER PRIMARY KEY, label INTEGER NOT NULL)")
        conn.execute(
            "INSERT INTO target_consensus(id, label) SELECT id, label FROM (" + TARGET_QUERY + ")",
            (args.before_created_at,),
        )
        totals = dict(conn.execute(
            "SELECT CASE label WHEN 1 THEN 'block' ELSE 'normal' END, COUNT(*) FROM target_consensus GROUP BY label"
        ).fetchall())
        current = dict(conn.execute(
            """
            SELECT CASE t.label WHEN 1 THEN 'block' ELSE 'normal' END || ':' || COALESCE(m.moderation_level, 'null'), COUNT(*)
            FROM target_consensus t JOIN raw_chat_messages m ON m.id = t.id
            GROUP BY t.label, m.moderation_level
            """
        ).fetchall())

        # Remove only previous automated-safe training examples that conflict
        # with a manually confirmed exact-message block.
        conn.execute(
            """
            DELETE FROM labeled_messages
            WHERE source = 'codex_direct_safe_ok'
              AND streamer_id = 'aflol'
              AND EXISTS (
                  SELECT 1 FROM target_consensus t
                  JOIN raw_chat_messages m ON m.id = t.id
                  WHERE t.label = 1
                    AND m.streamer_id = labeled_messages.streamer_id
                    AND COALESCE(m.user_id, '') = COALESCE(labeled_messages.user_id, '')
                    AND m.message = labeled_messages.message
              )
            """
        )
        conn.execute(
            """
            DELETE FROM labeled_messages
            WHERE source = 'codex_direct_safe_ok:aflol'
              AND streamer_id = 'global'
              AND EXISTS (
                  SELECT 1 FROM target_consensus t
                  JOIN raw_chat_messages m ON m.id = t.id
                  WHERE t.label = 1
                    AND COALESCE(m.user_id, '') = COALESCE(labeled_messages.user_id, '')
                    AND m.message = labeled_messages.message
              )
            """
        )

        # Only newly-unlabeled normal rows need a fresh raw/training label;
        # previously auto-safe rows already have an allow label and just gain
        # the exact-consensus review record below.
        conn.execute(
            """
            INSERT INTO labeled_messages(streamer_id, user_id, message, label, source, ts, created_at)
            SELECT m.streamer_id, m.user_id, m.message, t.label, 'manual_exact_consensus', m.ts, ?
            FROM target_consensus t JOIN raw_chat_messages m ON m.id = t.id
            WHERE (t.label = 1 OR m.moderation_level IS NULL)
              AND NOT EXISTS (
                  SELECT 1 FROM labeled_messages l
                  WHERE l.streamer_id = m.streamer_id
                    AND COALESCE(l.user_id, '') = COALESCE(m.user_id, '')
                    AND l.message = m.message AND l.label = t.label
                    AND l.source = 'manual_exact_consensus'
              )
            """,
            (now,),
        )
        conn.execute(
            """
            INSERT INTO labeled_messages(streamer_id, user_id, message, label, source, ts, created_at)
            SELECT 'global', m.user_id, m.message, t.label, 'manual_exact_consensus:aflol', m.ts, ?
            FROM target_consensus t JOIN raw_chat_messages m ON m.id = t.id
            WHERE (t.label = 1 OR m.moderation_level IS NULL)
              AND NOT EXISTS (
                  SELECT 1 FROM labeled_messages l
                  WHERE l.streamer_id = 'global'
                    AND COALESCE(l.user_id, '') = COALESCE(m.user_id, '')
                    AND l.message = m.message AND l.label = t.label
                    AND l.source = 'manual_exact_consensus:aflol'
              )
            """,
            (now,),
        )
        conn.execute(
            """
            UPDATE raw_chat_messages
            SET label = CASE (SELECT label FROM target_consensus t WHERE t.id = raw_chat_messages.id) WHEN 1 THEN 1 ELSE 0 END,
                label_source = CASE
                    WHEN (SELECT label FROM target_consensus t WHERE t.id = raw_chat_messages.id) = 1 THEN 'manual_exact_consensus'
                    WHEN moderation_level IS NULL THEN 'manual_exact_consensus'
                    ELSE label_source
                END,
                moderation_level = CASE (SELECT label FROM target_consensus t WHERE t.id = raw_chat_messages.id) WHEN 1 THEN 'block' ELSE 'allow' END,
                labeled_at = ?
            WHERE id IN (SELECT id FROM target_consensus)
              AND ((SELECT label FROM target_consensus t WHERE t.id = raw_chat_messages.id) = 1 OR moderation_level IS NULL)
            """,
            (now,),
        )
        conn.execute(
            """
            INSERT INTO raw_chat_reviews(raw_id, categories, severity, confidence, decision, reason, reviewer, reviewed_at)
            SELECT t.id, ?,
                   CASE t.label WHEN 1 THEN 'high' ELSE 'none' END,
                   1.0,
                   CASE t.label WHEN 1 THEN 'block' ELSE 'normal' END,
                   '동일 문장에 기존 수동 확정 라벨이 일관되게 존재',
                   'manual_exact_consensus', ?
            FROM target_consensus t
            ON CONFLICT(raw_id) DO NOTHING
            """,
            (json.dumps(["exact_manual_label_consensus"]), now),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    print(json.dumps({"applied": totals, "previous_levels": current}, ensure_ascii=False))


if __name__ == "__main__":
    main()
