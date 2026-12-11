#!/usr/bin/env python3
"""Apply the user-confirmed block policy for '역대급 미드차이' variants."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from chat_cut.moderation_db import get_raw_chat_message, upsert_raw_chat_review
from chat_cut.mod_webapp import _set_raw_moderation_level


ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"
BACKUP = ROOT / "data" / "moderation.before_epic_mid_gap_policy_20260912.db"

NORMAL_MENTION_IDS = {29828, 55444, 147765}
HOLD_MENTION_IDS = {250094}


def compact(message: str) -> str:
    return re.sub(r"[\s\"'“”‘’~ㅡ]+", "", message)


def matches_policy(message: str) -> bool:
    value = compact(message)
    return "역대급미드차이" in value or "역대급ㅁㄷㅊㅇ" in value


def main() -> None:
    with sqlite3.connect(DB, timeout=30) as conn:
        conn.row_factory = sqlite3.Row
        rows = [
            dict(row)
            for row in conn.execute(
                "SELECT id, message FROM raw_chat_messages WHERE streamer_id = 'aflol' ORDER BY id"
            )
            if matches_policy(str(row["message"]))
        ]

    # Live ingestion can add more matching rows between inspection and apply.
    assert len(rows) >= 139, len(rows)
    ids = {int(row["id"]) for row in rows}
    assert NORMAL_MENTION_IDS | HOLD_MENTION_IDS <= ids

    if BACKUP.exists():
        BACKUP.unlink()
    with sqlite3.connect(DB, timeout=30) as source, sqlite3.connect(BACKUP) as target:
        source.backup(target)

    counts = {"block": 0, "normal": 0, "hold": 0}
    for item in rows:
        raw_id = int(item["id"])
        if raw_id in NORMAL_MENTION_IDS:
            upsert_raw_chat_review(
                DB,
                raw_id,
                ["rejected_disparagement_mention"],
                "none",
                1.0,
                "normal",
                "역대급 미드차이 주장을 부정하거나 해당 비하를 말리는 문장",
                "user_rule_epic_mid_gap",
            )
            counts["normal"] += 1
            continue
        if raw_id in HOLD_MENTION_IDS:
            upsert_raw_chat_review(
                DB,
                raw_id,
                ["ambiguous_training_candidate", "quoted_disparagement"],
                "low",
                1.0,
                "hold",
                "역대급 미드차이 표현을 직접 주장하지 않고 가정적으로 인용한 문장",
                "user_rule_epic_mid_gap",
            )
            counts["hold"] += 1
            continue

        raw = get_raw_chat_message(DB, raw_id)
        if raw is None:
            raise RuntimeError(f"raw row missing: {raw_id}")
        _set_raw_moderation_level(raw, "block")
        upsert_raw_chat_review(
            DB,
            raw_id,
            ["lane_diff_superlative", "player_disparagement"],
            "high",
            1.0,
            "block",
            "사용자 확정: 역대급 미드차이와 그 표기 변형은 강한 선수 비하로 제재",
            "user_rule_epic_mid_gap",
        )
        counts["block"] += 1

    print({**counts, "total": len(rows), "backup": str(BACKUP)})


if __name__ == "__main__":
    main()
