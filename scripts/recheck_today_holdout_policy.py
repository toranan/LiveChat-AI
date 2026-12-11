#!/usr/bin/env python3
"""Re-evaluate only policy-created labels in the frozen Sep-12 holdout."""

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
            SELECT id,message FROM raw_chat_messages
            WHERE streamer_id='aflol' AND created_at >= ? AND id <= ?
              AND label_source='today_holdout_policy'
            ORDER BY id
            """,
            (START, SNAPSHOT_MAX_ID),
        ).fetchall()
        now = datetime.now(timezone.utc).isoformat()
        counts: Counter[str] = Counter()
        conn.execute("BEGIN IMMEDIATE")
        for row in rows:
            result = classify(str(row["message"]))
            if result is None:
                decision, category, reason = (
                    "caution",
                    "context_ambiguous",
                    "교정된 정책만으로 대상과 의도를 확정할 수 없어 주의로 분류",
                )
                label, level, severity, confidence = None, "caution", "low", 0.75
            else:
                decision, category, reason = result
                if decision == "block":
                    label, level, severity, confidence = 1, "block", "high", 0.995
                elif decision == "normal":
                    label, level, severity, confidence = 0, "allow", "none", 0.99
                else:
                    label, level, severity, confidence = None, "caution", "low", 0.75
            conn.execute(
                """
                UPDATE raw_chat_messages
                SET label=?,moderation_level=?,labeled_at=?
                WHERE id=? AND label_source='today_holdout_policy'
                """,
                (label, level, now, int(row["id"])),
            )
            conn.execute(
                """
                UPDATE raw_chat_reviews
                SET categories=?,severity=?,confidence=?,decision=?,reason=?,
                    reviewer='today_holdout_policy_review',reviewed_at=?
                WHERE raw_id=? AND reviewer='today_holdout_policy_review'
                """,
                (
                    json.dumps([category], ensure_ascii=False),
                    severity,
                    confidence,
                    decision,
                    reason,
                    now,
                    int(row["id"]),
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
        manifest = json.loads(REPORT.read_text(encoding="utf-8"))
        manifest["corrected_at"] = now
        manifest["policy_rechecked_rows"] = len(rows)
        manifest["policy_recheck_decisions"] = dict(counts)
        manifest["totals"] = dict(totals)
        REPORT.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"rechecked": len(rows), "decisions": counts, "totals": dict(totals)}, ensure_ascii=False))
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()
