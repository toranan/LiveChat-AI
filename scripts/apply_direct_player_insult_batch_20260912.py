#!/usr/bin/env python3
"""Apply the confirmed direct-player-insult policy to a reviewed candidate batch."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from chat_cut.moderation_db import get_raw_chat_message, upsert_raw_chat_review
from chat_cut.mod_webapp import _set_raw_moderation_level


ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"
BACKUP = ROOT / "data" / "moderation.before_direct_player_insults_20260912.db"

NORMAL_IDS = {
    23418, 63890, 136100, 137152, 145991, 158237, 176727, 181376,
    200577, 236360, 260926, 71968, 74753, 88742, 117099, 124658,
}

CAUTION_IDS = {40722, 147483, 157458, 217583, 852, 78116, 122017}

HOLD_IDS = {143390}

BLOCK_IDS = {
    23449, 26765, 27056, 27334, 27987, 28041, 28042, 28699, 30035,
    30113, 30478, 35116, 36556, 38605, 41843, 45747, 49889, 51873,
    55754, 61354, 61519, 64524, 81974, 130195, 130203, 130236,
    131890, 145545, 147215, 158821, 160129, 160538, 160583, 160758,
    166165, 169563, 170207, 175544, 175550, 177452, 179429, 183807,
    185697, 185758, 186686, 194924, 196045, 211483, 212485, 212540,
    213087, 214532, 215466, 220124, 226031, 226343, 239763, 245659,
    246434, 251175, 253027, 258786, 260852, 263756, 268649, 274796,
    49755, 86820, 122364,
}


def main() -> None:
    all_ids = NORMAL_IDS | CAUTION_IDS | HOLD_IDS | BLOCK_IDS
    assert len(all_ids) == 93
    assert len(BLOCK_IDS) == 69
    assert len(NORMAL_IDS) == 16
    assert len(CAUTION_IDS) == 7
    assert len(HOLD_IDS) == 1

    if BACKUP.exists():
        BACKUP.unlink()
    with sqlite3.connect(DB, timeout=30) as source, sqlite3.connect(BACKUP) as target:
        source.backup(target)

    for raw_id in sorted(NORMAL_IDS):
        upsert_raw_chat_review(
            DB,
            raw_id,
            ["non_disparaging_context"],
            "none",
            0.98,
            "normal",
            "선수 욕설 후보 문맥 검수: 칭찬·옹호·사실 전달 또는 챔피언 대상 표현",
            "codex_direct_player_insult_batch",
        )

    for raw_id in sorted(CAUTION_IDS):
        upsert_raw_chat_review(
            DB,
            raw_id,
            ["gameplay_sarcasm"],
            "low",
            0.9,
            "caution",
            "선수 자체가 아니라 특정 스킬·판단·플레이를 강하게 비꼰 표현",
            "codex_direct_player_insult_batch",
        )

    for raw_id in sorted(HOLD_IDS):
        upsert_raw_chat_review(
            DB,
            raw_id,
            ["ambiguous_training_candidate", "incomplete_career_reference"],
            "low",
            0.5,
            "hold",
            "도란방출은 문장이 미완성이라 옹호와 방출 요구를 구분하기 어려움",
            "codex_direct_player_insult_batch",
        )

    for raw_id in sorted(BLOCK_IDS):
        raw = get_raw_chat_message(DB, raw_id)
        if raw is None:
            raise RuntimeError(f"raw row missing: {raw_id}")
        _set_raw_moderation_level(raw, "block")
        upsert_raw_chat_review(
            DB,
            raw_id,
            ["direct_player_disparagement"],
            "high",
            0.995,
            "block",
            "사용자 확정: 실제 선수에 대한 직접 욕설·인격 공격·퇴출 요구는 제재",
            "codex_direct_player_insult_batch",
        )

    print(
        {
            "total": len(all_ids),
            "block": len(BLOCK_IDS),
            "normal": len(NORMAL_IDS),
            "caution": len(CAUTION_IDS),
            "hold": len(HOLD_IDS),
            "backup": str(BACKUP),
        }
    )


if __name__ == "__main__":
    main()
