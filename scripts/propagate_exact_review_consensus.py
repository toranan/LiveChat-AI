#!/usr/bin/env python3
"""Propagate conservative review decisions to exact duplicate raw messages.

Normal decisions are intentionally excluded because short messages can change
meaning with context. Caution/hold decisions are safe to propagate as queues.
Block propagation is restricted to categories whose meaning is stable in the
message itself.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from pathlib import Path

from chat_cut.moderation_db import (
    get_raw_chat_message,
    get_raw_chat_review,
    upsert_raw_chat_review,
)
from chat_cut.mod_webapp import _set_raw_moderation_level


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "moderation.db"
STABLE_BLOCK_CATEGORY_FRAGMENTS = (
    "myeongje",
    "player_derogatory_label",
    "player_slang_disparagement",
    "direct_player_disparagement",
    "lane_diff_superlative",
    "family_harassment",
    "career_disparagement",
    "career_player_disparagement",
    "bench_mockery",
    "bench_mid_mockery",
    "politic",
    "sexual",
    "appearance",
    "gender",
    "fandom",
    "chat_user",
    "direct_insult",
    "person_threat",
    "insult",
)


def load_candidates(db_path: Path) -> list[dict]:
    with sqlite3.connect(db_path, timeout=30) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            WITH consensus AS (
                SELECT
                    m.message,
                    MIN(r.decision) AS decision,
                    MIN(r.categories) AS categories,
                    MIN(r.reason) AS reason
                FROM raw_chat_reviews r
                JOIN raw_chat_messages m ON m.id = r.raw_id
                GROUP BY m.message
                HAVING COUNT(DISTINCT r.decision) = 1
            )
            SELECT m.id, c.decision, c.categories, c.reason
            FROM raw_chat_messages m
            JOIN consensus c ON c.message = m.message
            LEFT JOIN raw_chat_reviews r ON r.raw_id = m.id
            WHERE m.streamer_id = 'aflol'
              AND r.raw_id IS NULL
              AND m.moderation_level IS NULL
              AND c.decision IN ('block', 'caution', 'hold')
            ORDER BY m.id
            """
        ).fetchall()

    candidates: list[dict] = []
    for row in rows:
        item = dict(row)
        if item["decision"] == "block":
            category_text = str(item["categories"] or "").casefold()
            if not any(fragment in category_text for fragment in STABLE_BLOCK_CATEGORY_FRAGMENTS):
                continue
        candidates.append(item)
    return candidates


def backup_database(db_path: Path, backup_path: Path) -> None:
    if backup_path.exists():
        backup_path.unlink()
    with sqlite3.connect(db_path, timeout=30) as source, sqlite3.connect(backup_path) as target:
        source.backup(target)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--backup",
        type=Path,
        default=ROOT / "data" / "moderation.before_exact_propagation_20260912.db",
    )
    args = parser.parse_args()

    candidates = load_candidates(args.db)
    counts = Counter(str(item["decision"]) for item in candidates)
    print(json.dumps({"candidates": len(candidates), "decisions": counts}, ensure_ascii=False))
    if not args.apply:
        return

    backup_database(args.db, args.backup)
    applied = Counter()
    skipped = 0
    for item in candidates:
        raw_id = int(item["id"])
        if get_raw_chat_review(args.db, raw_id) is not None:
            skipped += 1
            continue
        raw = get_raw_chat_message(args.db, raw_id)
        if raw is None or raw.get("moderation_level") is not None:
            skipped += 1
            continue

        try:
            categories = json.loads(str(item["categories"] or "[]"))
        except (TypeError, ValueError):
            categories = []
        if not isinstance(categories, list):
            categories = []
        categories = [str(category) for category in categories]
        if "exact_duplicate_propagation" not in categories:
            categories.append("exact_duplicate_propagation")

        decision = str(item["decision"])
        if decision == "block":
            _set_raw_moderation_level(raw, "block")
            severity = "high"
        else:
            severity = "low"
        source_reason = str(item["reason"] or "동일 문장에 확정된 검수 결정 존재")
        upsert_raw_chat_review(
            args.db,
            raw_id,
            categories,
            severity,
            0.995,
            decision,
            f"완전 동일 문장 확정 라벨 전파: {source_reason}",
            "exact_consensus_propagation",
        )
        applied[decision] += 1

    print(
        json.dumps(
            {
                "applied": sum(applied.values()),
                "decisions": applied,
                "skipped_concurrent_changes": skipped,
                "backup": str(args.backup),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
