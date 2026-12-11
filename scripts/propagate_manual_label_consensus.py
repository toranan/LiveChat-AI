#!/usr/bin/env python3
"""Apply exact-message consensus from prior manual labels to unrevised raw chat."""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "moderation.db"


def load_targets(db_path: Path) -> list[sqlite3.Row]:
    conn = sqlite3.connect(db_path, timeout=60)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(
            """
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
              AND r.raw_id IS NULL
              AND (
                    m.moderation_level IS NULL
                    OR (m.moderation_level = 'allow' AND m.label_source LIKE 'codex%')
                  )
            ORDER BY m.id
            """
        ).fetchall()
    finally:
        conn.close()


def insert_label_once(conn: sqlite3.Connection, streamer_id: str, user_id: str | None, message: str, label: int, source: str, ts: float, now: str) -> None:
    exists = conn.execute(
        """
        SELECT 1 FROM labeled_messages
        WHERE streamer_id = ? AND COALESCE(user_id, '') = COALESCE(?, '')
          AND message = ? AND label = ? AND source = ?
        LIMIT 1
        """,
        (streamer_id, user_id, message, label, source),
    ).fetchone()
    if exists is None:
        conn.execute(
            """
            INSERT INTO labeled_messages(streamer_id, user_id, message, label, source, ts, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (streamer_id, user_id, message, label, source, ts, now),
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    rows = load_targets(args.db)
    counts = Counter("block" if int(row["label"]) else "normal" for row in rows)
    print(json.dumps({"candidates": len(rows), "decisions": counts}, ensure_ascii=False))
    if not args.apply:
        return

    now = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(args.db, timeout=60)
    try:
        conn.execute("BEGIN IMMEDIATE")
        applied = Counter()
        for row in rows:
            label = int(row["label"])
            level = "block" if label else "allow"
            source = "manual_exact_consensus"
            # Replace a previous automated-safe label only for this exact raw row.
            conn.execute(
                """
                DELETE FROM labeled_messages
                WHERE streamer_id = ? AND COALESCE(user_id, '') = COALESCE(?, '')
                  AND message = ? AND source = 'codex_direct_safe_ok'
                """,
                (row["streamer_id"], row["user_id"], row["message"]),
            )
            conn.execute(
                """
                DELETE FROM labeled_messages
                WHERE streamer_id = 'global' AND COALESCE(user_id, '') = COALESCE(?, '')
                  AND message = ? AND source = 'codex_direct_safe_ok:aflol'
                """,
                (row["user_id"], row["message"]),
            )
            insert_label_once(conn, row["streamer_id"], row["user_id"], row["message"], label, source, float(row["ts"]), now)
            insert_label_once(conn, "global", row["user_id"], row["message"], label, f"{source}:aflol", float(row["ts"]), now)
            conn.execute(
                """
                UPDATE raw_chat_messages
                SET label = ?, label_source = ?, moderation_level = ?, labeled_at = ?
                WHERE id = ?
                """,
                (label, source, level, now, row["id"]),
            )
            categories = ["exact_manual_label_consensus"]
            conn.execute(
                """
                INSERT INTO raw_chat_reviews(raw_id, categories, severity, confidence, decision, reason, reviewer, reviewed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(raw_id) DO UPDATE SET
                    categories=excluded.categories, severity=excluded.severity,
                    confidence=excluded.confidence, decision=excluded.decision,
                    reason=excluded.reason, reviewer=excluded.reviewer, reviewed_at=excluded.reviewed_at
                """,
                (
                    row["id"], json.dumps(categories), "high" if label else "none", 1.0,
                    "block" if label else "normal", "동일 문장에 기존 수동 확정 라벨이 일관되게 존재",
                    "manual_exact_consensus", now,
                ),
            )
            applied["block" if label else "normal"] += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    print(json.dumps({"applied": sum(applied.values()), "decisions": applied}, ensure_ascii=False))


if __name__ == "__main__":
    main()
