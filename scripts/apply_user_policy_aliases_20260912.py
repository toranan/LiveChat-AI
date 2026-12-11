#!/usr/bin/env python3
"""Apply the user's newly confirmed alias and gameplay-reaction decisions."""

from __future__ import annotations

from pathlib import Path

from chat_cut.moderation_db import get_raw_chat_message, upsert_raw_chat_review
from chat_cut.mod_webapp import _set_raw_moderation_level

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"

NORMAL_IDS = {
    # User-confirmed short gameplay/player reactions.
    22828, 50023, 51423, 131272, 142597, 222876, 271990, 279420, 281967,
    # User-provided game-state / champion / team-play examples.
    282715, 282729, 282741, 282754, 282775,
}

BLOCKS = {
    # 오너시치 is a confirmed player derogatory label; death/penalty variants do not soften it.
    14871: ("player_derogatory_label", "오너시치 멸칭과 사형 표현을 결합해 선수 조롱"),
    54682: ("player_derogatory_label", "오너시치 멸칭과 사형 표현을 결합해 선수 조롱"),
    54800: ("player_derogatory_label", "오너시치 멸칭과 사형 표현을 결합해 선수 조롱"),
    213438: ("player_derogatory_label", "오너시치 멸칭과 사형 표현을 결합해 선수 조롱"),
    223199: ("player_derogatory_label", "오너시치 멸칭과 사형 표현을 결합해 선수 조롱"),
    244757: ("player_derogatory_label", "오너시치 멸칭과 사형 표현을 결합해 선수 조롱"),
    244821: ("player_derogatory_label", "오너시치 멸칭과 사형 표현을 결합해 선수 조롱"),
    271820: ("player_derogatory_label", "오너시치 멸칭과 사형 표현을 결합해 선수 조롱"),
    282026: ("player_derogatory_label", "오너시치 멸칭과 사형 표현을 결합해 선수 조롱"),
    282069: ("player_derogatory_label", "오너시치 멸칭과 사형 표현을 결합해 선수 조롱"),
    282254: ("player_derogatory_label", "오너시치 멸칭과 사형 표현을 결합해 선수 조롱"),
    # User-confirmed repeated player/team disparagement and exit mockery.
    278809: ("player_disparagement", "역체롤을 매판 쳐발린다고 강하게 조롱"),
    279344: ("player_disparagement", "역체롤을 매판 쳐발린다고 강하게 조롱"),
    279636: ("player_disparagement", "역체롤을 매판 쳐발린다고 강하게 조롱"),
    279854: ("player_disparagement", "역체롤을 매판 쳐발린다고 강하게 조롱"),
    281426: ("player_disparagement", "역체롤을 매판 쳐발린다고 강하게 조롱"),
    282114: ("player_disparagement", "역체롤을 매판 쳐발린다고 강하게 조롱"),
    281638: ("career_player_disparagement", "도란을 방출톤으로 부르며 퇴출 조롱"),
    282153: ("player_disparagement", "구버지 멸칭과 오너 수준 비하를 결합"),
    282432: ("lane_diff_superlative", "역대급 미드차이로 선수 라인을 강하게 조롱"),
    # User-confirmed 구버러지 spacing/variant family.
    102636: ("player_derogatory_label", "구버러지 멸칭 사용"),
    130604: ("player_derogatory_label", "구버러지 멸칭 사용"),
    130689: ("player_derogatory_label", "구버러지 멸칭 사용"),
    197681: ("player_derogatory_label", "구버러지 멸칭 사용"),
    280026: ("player_derogatory_label", "구버러지 멸칭 사용"),
    282306: ("player_derogatory_label", "구 버 러 지 띄어쓰기 변형 멸칭 사용"),
    282316: ("player_derogatory_label", "구 버 러 지 띄어쓰기 변형 멸칭 사용"),
    282323: ("player_derogatory_label", "구 버 러 지 띄어쓰기 변형 멸칭 사용"),
}


def main() -> None:
    for raw_id in sorted(NORMAL_IDS):
        raw = get_raw_chat_message(DB, raw_id)
        if raw is None:
            raise RuntimeError(f"raw row missing: {raw_id}")
        _set_raw_moderation_level(raw, "allow")
        upsert_raw_chat_review(
            DB, raw_id, ["gameplay_or_short_reaction_allowed"], "none", 1.0, "normal",
            "사용자 확정: 경기·챔피언·운영 평가 또는 짧은 반응은 허용",
            "user_policy_aliases_20260912",
        )
    for raw_id, (category, reason) in sorted(BLOCKS.items()):
        raw = get_raw_chat_message(DB, raw_id)
        if raw is None:
            raise RuntimeError(f"raw row missing: {raw_id}")
        _set_raw_moderation_level(raw, "block")
        upsert_raw_chat_review(
            DB, raw_id, [category], "high", 1.0, "block", reason,
            "user_policy_aliases_20260912",
        )
    print({"normal": len(NORMAL_IDS), "block": len(BLOCKS)})


if __name__ == "__main__":
    main()
