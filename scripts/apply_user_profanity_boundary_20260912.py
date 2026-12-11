#!/usr/bin/env python3
"""Apply the user-confirmed hostile-profanity boundary."""

from pathlib import Path

from chat_cut.moderation_db import get_raw_chat_message, upsert_raw_chat_review
from chat_cut.mod_webapp import _set_raw_moderation_level

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"

BLOCKS = {
    280209: ("hostile_gameplay_disparagement", "오더 담당을 지목해 ㅈ같이 못한다고 공격"),
    281650: ("caster_disparagement", "해설자를 편파라고 부르며 뒤지누 욕설로 공격"),
    288808: ("player_disparagement", "역체롤을 매판 쳐발린다고 강하게 조롱"),
    279301: ("hostile_gameplay_disparagement", "용 오브젝트 판단을 비판하며 선수·팀을 ㅄ새끼들이라 직접 욕함"),
}


def main() -> None:
    for raw_id, (category, reason) in BLOCKS.items():
        raw = get_raw_chat_message(DB, raw_id)
        if raw is None:
            raise RuntimeError(f"raw row missing: {raw_id}")
        _set_raw_moderation_level(raw, "block")
        upsert_raw_chat_review(DB, raw_id, [category], "high", 1.0, "block", reason, "user_profanity_boundary_20260912")
    print({"block": len(BLOCKS)})


if __name__ == "__main__":
    main()
