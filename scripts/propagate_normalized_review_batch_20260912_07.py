#!/usr/bin/env python3
"""Propagate audited normalized review groups, excluding context-sensitive praise."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

from chat_cut.ax_moderation import normalize_group_text
from chat_cut.moderation_db import (
    get_raw_chat_message,
    get_raw_chat_review,
    upsert_raw_chat_review,
)
from chat_cut.mod_webapp import _set_raw_moderation_level


ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"
BACKUP = ROOT / "data" / "moderation.before_normalized_batch07_20260912.db"

# These normalized groups can be praise or a neutral team cheer depending on
# surrounding context, so they must never inherit a block decision blindly.
EXCLUDED_BLOCK_KEYS = {
    normalize_group_text("티원ㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋ"),
    normalize_group_text("국대 미드 ㅋㅋㅋㅋ"),
}


def load_candidates() -> list[dict]:
    with sqlite3.connect(DB, timeout=30) as conn:
        conn.row_factory = sqlite3.Row
        reviewed = conn.execute(
            """
            SELECT m.message, r.decision, r.categories, r.reason
            FROM raw_chat_reviews r
            JOIN raw_chat_messages m ON m.id = r.raw_id
            """
        ).fetchall()
        pending = conn.execute(
            """
            SELECT m.id, m.message
            FROM raw_chat_messages m
            LEFT JOIN raw_chat_reviews r ON r.raw_id = m.id
            WHERE m.streamer_id = 'aflol'
              AND r.raw_id IS NULL
              AND m.moderation_level IS NULL
            ORDER BY m.id
            """
        ).fetchall()

    groups: dict[str, dict] = defaultdict(
        lambda: {"decisions": set(), "categories": [], "reasons": []}
    )
    for row in reviewed:
        key = normalize_group_text(str(row["message"]))
        if not key:
            continue
        groups[key]["decisions"].add(str(row["decision"]))
        groups[key]["categories"].append(str(row["categories"] or "[]"))
        groups[key]["reasons"].append(str(row["reason"] or ""))

    candidates: list[dict] = []
    for row in pending:
        key = normalize_group_text(str(row["message"]))
        group = groups.get(key)
        if not group or len(group["decisions"]) != 1:
            continue
        decision = next(iter(group["decisions"]))
        if decision not in {"block", "caution", "hold"}:
            continue
        if decision == "block" and key in EXCLUDED_BLOCK_KEYS:
            continue
        candidates.append(
            {
                "id": int(row["id"]),
                "decision": decision,
                "categories": group["categories"][0],
                "reason": group["reasons"][0],
            }
        )
    return candidates


def main() -> None:
    candidates = load_candidates()
    counts = Counter(str(item["decision"]) for item in candidates)
    # This dated batch was manually audited by normalized group. Live ingestion
    # may add rows but must not create an unexpected decision type.
    assert set(counts) <= {"block", "caution", "hold"}

    if BACKUP.exists():
        BACKUP.unlink()
    with sqlite3.connect(DB, timeout=30) as source, sqlite3.connect(BACKUP) as target:
        source.backup(target)

    applied = Counter()
    for item in candidates:
        raw_id = int(item["id"])
        if get_raw_chat_review(DB, raw_id) is not None:
            continue
        raw = get_raw_chat_message(DB, raw_id)
        if raw is None or raw.get("moderation_level") is not None:
            continue

        try:
            categories = json.loads(str(item["categories"] or "[]"))
        except (TypeError, ValueError):
            categories = []
        if not isinstance(categories, list):
            categories = []
        categories = [str(value) for value in categories]
        categories.append("normalized_variant_propagation")

        decision = str(item["decision"])
        if decision == "block":
            _set_raw_moderation_level(raw, "block")
            severity = "high"
        else:
            severity = "low"
        upsert_raw_chat_review(
            DB,
            raw_id,
            categories,
            severity,
            0.99,
            decision,
            f"검수된 표기 변형 묶음 전파: {item['reason']}",
            "normalized_consensus_batch07",
        )
        applied[decision] += 1

    print(
        {
            "candidates": dict(counts),
            "applied": dict(applied),
            "total_applied": sum(applied.values()),
            "backup": str(BACKUP),
        }
    )


if __name__ == "__main__":
    main()
