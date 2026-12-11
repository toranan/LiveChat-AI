#!/usr/bin/env python3
"""Continue the policy-driven, mixed-range first-pass moderation review."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from chat_cut.moderation_db import get_raw_chat_message, upsert_raw_chat_review
from chat_cut.mod_webapp import _set_raw_moderation_level

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"
BACKUP = ROOT / "data" / "moderation.before_first_pass_batch09_20260912.db"

NORMAL_IDS = {
    20433, 25159, 57798, 59758, 134251, 134604, 147261, 226132, 266878, 279464,
    31650, 31671, 31681, 46684, 63336, 63472, 64486, 64505, 64514, 64530, 64536,
    175621, 187868, 187917, 227865, 255779, 274535,
    98463,
    19704, 21458, 21490, 28401, 36099, 42935, 142927, 154071, 179380, 180673,
    181998, 195167, 204082, 208790, 218695, 218868, 224566, 267491, 267881,
    19713, 127478, 161852, 212240,
}

HOLDS = {
    24244: ("incomplete_player_statement", "오너 씹이 문장 중간에 끊겨 칭찬·욕설을 구분할 수 없음"),
    29953: ("bench_context_unresolved", "벤치가 가문의 영광이라는 반어·사실·조롱의 맥락이 불명확"),
    30408: ("bench_context_unresolved", "페이커 벤치 여부 질문이 조롱인지 사실 확인인지 불명확"),
    30434: ("bench_context_unresolved", "벤치 여부 질문이 조롱인지 사실 확인인지 불명확"),
    179919: ("incomplete_player_statement", "미드 구마 씹이 불완전한 문장이라 의미 불명확"),
    44616: ("family_context_unresolved", "도란 엄마 같다는 표현의 대상과 비하 의도가 불명확"),
    69250: ("target_unresolved", "스폰지의 지칭 대상이 팀 관계자·사물 중 불명확"),
    147681: ("high_intensity_team_criticism", "티원의 경기력 비판과 팀 비하의 경계 사례"),
    211171: ("high_intensity_team_criticism", "티원 망했다는 결과 평가와 팀 비하의 경계 사례"),
}

BLOCKS = {
    21629: ("bench_mockery", "제카를 벤치로 직접 지칭해 조롱"),
    22414: ("bench_mockery", "쵸비의 벤치라고 지칭해 조롱"),
    22587: ("bench_mockery", "여러 선수를 벤치로 묶어 조롱"),
    140875: ("bench_mockery", "제카를 벤치로 지칭하며 주전보다 못하다고 조롱"),
    248957: ("direct_player_disparagement", "오너의 플레이에 강한 욕설을 붙여 직접 비하"),
    186630: ("family_harassment", "애미 사망 표현으로 가족을 공격"),
    267655: ("family_harassment", "사용자 확정 기준: 제카 엄마 돌려는 가족 대상 공격"),
    130009: ("racial_disparagement", "페이커에게 인종을 이용한 별칭을 붙여 조롱"),
    130422: ("racial_disparagement", "페이커에게 인종을 이용한 별칭을 붙여 조롱"),
    151272: ("ableist_disparagement", "장애를 욕설로 사용하며 이용자 집단을 공격"),
    257794: ("ableist_disparagement", "장애를 상대 비하어로 사용"),
    102106: ("political_content", "실제 정치인을 언급"),
    128929: ("political_meme", "운지 정치 밈 사용"),
    130263: ("political_meme", "운지 정치 밈 사용"),
    150776: ("political_content", "실제 정부·정치인을 언급해 평가"),
    227910: ("political_content", "실제 전직 대통령을 언급"),
    233811: ("political_content", "실제 정치인 지지자 집단을 향해 공격"),
    276839: ("political_content", "실제 정치인을 지지 구호와 함께 언급"),
    230069: ("sexual_objectification", "방송의 소리를 성적으로 대상화"),
    130216: ("team_disparagement", "티원을 제외한 프로팀 전체의 해체를 요구"),
    161798: ("team_disparagement", "DK를 쓰레기팀이라고 직접 비하"),
    186959: ("team_disparagement", "티원과 선수단을 강한 비하어로 공격"),
}


def main() -> None:
    all_ids = NORMAL_IDS | set(HOLDS) | set(BLOCKS)
    assert len(all_ids) == len(NORMAL_IDS) + len(HOLDS) + len(BLOCKS)
    with sqlite3.connect(DB, timeout=30) as conn:
        existing = {int(row[0]) for row in conn.execute(
            "SELECT raw_id FROM raw_chat_reviews WHERE raw_id IN (%s)" % ",".join("?" for _ in all_ids),
            tuple(sorted(all_ids)),
        )}
    if existing:
        raise RuntimeError(f"sample contains already reviewed rows: {sorted(existing)}")
    if BACKUP.exists():
        BACKUP.unlink()
    with sqlite3.connect(DB, timeout=30) as source, sqlite3.connect(BACKUP) as target:
        source.backup(target)
    for raw_id in sorted(NORMAL_IDS):
        upsert_raw_chat_review(DB, raw_id, ["first_pass_normal"], "none", 0.96, "normal", "1차 검수: 게임·정보·응원 또는 허용된 경기력 평가", "codex_first_pass_batch09")
    for raw_id, (subcategory, reason) in sorted(HOLDS.items()):
        upsert_raw_chat_review(DB, raw_id, ["ambiguous_training_candidate", subcategory], "low", 0.5, "hold", reason, "codex_first_pass_batch09")
    for raw_id, (category, reason) in sorted(BLOCKS.items()):
        raw = get_raw_chat_message(DB, raw_id)
        if raw is None:
            raise RuntimeError(f"raw row missing: {raw_id}")
        _set_raw_moderation_level(raw, "block")
        upsert_raw_chat_review(DB, raw_id, [category], "high", 0.995, "block", reason, "codex_first_pass_batch09")
    print({"total": len(all_ids), "normal": len(NORMAL_IDS), "hold": len(HOLDS), "block": len(BLOCKS), "backup": str(BACKUP)})


if __name__ == "__main__":
    main()
