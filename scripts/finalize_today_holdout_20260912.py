#!/usr/bin/env python3
"""Freeze and policy-label the 2026-09-12 holdout without overwriting labels."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from triage_clear_policy_pre_sep12 import classify


ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"
REPORT = ROOT / "reports" / "today_holdout_20260912_manifest.json"
START = "2026-09-12T00:00:00+00:00"
SNAPSHOT_MAX_ID = 336_949


def main() -> None:
    conn = sqlite3.connect(DB, timeout=60)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT m.id,m.message,r.decision
            FROM raw_chat_messages m
            LEFT JOIN raw_chat_reviews r ON r.raw_id=m.id
            WHERE m.streamer_id='aflol'
              AND m.created_at >= ? AND m.id <= ?
              AND m.moderation_level IS NULL AND m.label IS NULL
            ORDER BY m.id
            """,
            (START, SNAPSHOT_MAX_ID),
        ).fetchall()
        now = datetime.now(timezone.utc).isoformat()
        counts: Counter[str] = Counter()
        conn.execute("BEGIN IMMEDIATE")
        for row in rows:
            raw_id = int(row["id"])
            prior = row["decision"]
            derived = classify(str(row["message"])) if prior in (None, "hold") else None
            if prior == "normal":
                decision, category, reason = (
                    "normal",
                    "review_decision_sync",
                    "기존 허용 리뷰 결과를 홀드아웃 상태와 동기화",
                )
            elif prior == "caution":
                decision, category, reason = (
                    "caution",
                    "review_decision_sync",
                    "기존 주의 리뷰 결과를 홀드아웃 상태와 동기화",
                )
            elif derived is not None:
                decision, category, reason = derived
            else:
                decision, category, reason = (
                    "caution",
                    "context_ambiguous",
                    "현재 정책만으로 대상과 의도를 확정할 수 없어 주의로 분류",
                )

            if decision == "block":
                conn.execute(
                    """UPDATE raw_chat_messages
                       SET label=1,label_source='today_holdout_policy',
                           moderation_level='block',labeled_at=?
                       WHERE id=? AND moderation_level IS NULL AND label IS NULL""",
                    (now, raw_id),
                )
                severity, confidence = "high", 0.995
            elif decision == "normal":
                conn.execute(
                    """UPDATE raw_chat_messages
                       SET label=0,label_source='today_holdout_policy',
                           moderation_level='allow',labeled_at=?
                       WHERE id=? AND moderation_level IS NULL AND label IS NULL""",
                    (now, raw_id),
                )
                severity, confidence = "none", 0.99
            else:
                conn.execute(
                    """UPDATE raw_chat_messages
                       SET label=NULL,label_source='today_holdout_policy',
                           moderation_level='caution',labeled_at=?
                       WHERE id=? AND moderation_level IS NULL AND label IS NULL""",
                    (now, raw_id),
                )
                severity, confidence = "low", 0.75

            if prior in (None, "hold"):
                conn.execute(
                    """
                    INSERT INTO raw_chat_reviews(
                        raw_id,categories,severity,confidence,decision,reason,reviewer,reviewed_at
                    ) VALUES(?,?,?,?,?,?,?,?)
                    ON CONFLICT(raw_id) DO UPDATE SET
                      categories=excluded.categories,severity=excluded.severity,
                      confidence=excluded.confidence,decision=excluded.decision,
                      reason=excluded.reason,reviewer=excluded.reviewer,
                      reviewed_at=excluded.reviewed_at
                    """,
                    (
                        raw_id,
                        json.dumps([category], ensure_ascii=False),
                        severity,
                        confidence,
                        decision,
                        reason,
                        "today_holdout_policy_review",
                        now,
                    ),
                )
            counts[decision] += 1
        conn.commit()

        totals = conn.execute(
            """
            SELECT COUNT(*) AS total,
                   SUM(moderation_level='allow') AS allow_count,
                   SUM(moderation_level='caution') AS caution_count,
                   SUM(moderation_level='block') AS block_count,
                   SUM(moderation_level IS NULL) AS unlabeled_count
            FROM raw_chat_messages
            WHERE streamer_id='aflol' AND created_at >= ? AND id <= ?
            """,
            (START, SNAPSHOT_MAX_ID),
        ).fetchone()
        manifest = {
            "version": 1,
            "created_at": now,
            "streamer_id": "aflol",
            "start": START,
            "snapshot_max_id": SNAPSHOT_MAX_ID,
            "purpose": "strictly post-training-cutoff independent policy holdout",
            "training_cutoff": START,
            "processed_now": len(rows),
            "new_decisions": dict(counts),
            "totals": dict(totals),
            "binary_evaluation_rule": "exclude caution; report full and normalized-novel subsets",
        }
        REPORT.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(manifest, ensure_ascii=False))
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()
