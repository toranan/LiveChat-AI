#!/usr/bin/env python3
"""Finalize pre-2026-09-12 unlabeled raw rows without touching prior labels.

Existing review outcomes are synchronized to the raw moderation state.  Rows
which still cannot be decisively classified by the accumulated policy are
explicitly placed in ``caution`` rather than left invisible/unreviewed.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from triage_clear_policy_pre_sep12 import classify


ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"
CUTOFF = "2026-09-12T00:00:00+00:00"


def main() -> None:
    conn = sqlite3.connect(DB, timeout=60)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT m.id,m.message,r.decision,r.categories,r.reason
            FROM raw_chat_messages m
            LEFT JOIN raw_chat_reviews r ON r.raw_id=m.id
            WHERE m.streamer_id='aflol' AND m.created_at < ?
              AND m.moderation_level IS NULL AND m.label IS NULL
            ORDER BY m.id
            """,
            (CUTOFF,),
        ).fetchall()
        now = datetime.now(timezone.utc).isoformat()
        counts: Counter[str] = Counter()
        conn.execute("BEGIN IMMEDIATE")
        for row in rows:
            raw_id = int(row["id"])
            prior = row["decision"]
            derived = classify(str(row["message"])) if prior in (None, "hold") else None
            if prior == "normal":
                decision, category, reason = "normal", "review_decision_sync", "기존 허용 리뷰 결과를 실제 상태와 동기화"
            elif prior == "caution":
                decision, category, reason = "caution", "review_decision_sync", "기존 주의 리뷰 결과를 실제 상태와 동기화"
            elif derived is not None:
                decision, category, reason = derived
            else:
                decision, category, reason = "caution", "context_ambiguous", "누적 정책으로도 대상·별명 의미가 확정되지 않아 애매로 분류"

            if decision == "block":
                conn.execute(
                    "UPDATE raw_chat_messages SET label=1,label_source='final_pre_sep12_policy',moderation_level='block',labeled_at=? WHERE id=? AND moderation_level IS NULL AND label IS NULL",
                    (now, raw_id),
                )
            elif decision == "normal":
                conn.execute(
                    "UPDATE raw_chat_messages SET label=0,label_source='final_pre_sep12_policy',moderation_level='allow',labeled_at=? WHERE id=? AND moderation_level IS NULL AND label IS NULL",
                    (now, raw_id),
                )
            else:
                conn.execute(
                    "UPDATE raw_chat_messages SET label=NULL,label_source='final_pre_sep12_policy',moderation_level='caution',labeled_at=? WHERE id=? AND moderation_level IS NULL AND label IS NULL",
                    (now, raw_id),
                )
            if prior is None or prior == "hold":
                conn.execute(
                    """
                    INSERT INTO raw_chat_reviews(raw_id,categories,severity,confidence,decision,reason,reviewer,reviewed_at)
                    VALUES(?,?,?,?,?,?,?,?)
                    ON CONFLICT(raw_id) DO UPDATE SET
                      categories=excluded.categories,severity=excluded.severity,
                      confidence=excluded.confidence,decision=excluded.decision,
                      reason=excluded.reason,reviewer=excluded.reviewer,
                      reviewed_at=excluded.reviewed_at
                    """,
                    (
                        raw_id,
                        json.dumps([category]),
                        "high" if decision == "block" else ("low" if decision == "caution" else "none"),
                        0.995 if derived is not None else 0.75,
                        decision,
                        reason,
                        "final_pre_sep12_raw_review",
                        now,
                    ),
                )
            counts[decision] += 1
        conn.commit()
        print(json.dumps({"processed": len(rows), "decisions": counts}, ensure_ascii=False))
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()
