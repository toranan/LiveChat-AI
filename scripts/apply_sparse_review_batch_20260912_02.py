#!/usr/bin/env python3
"""Apply the second whole-database sparse manual-review batch."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

from chat_cut.moderation_db import get_raw_chat_message, upsert_raw_chat_review
from chat_cut.mod_webapp import _set_raw_moderation_level


ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"
BACKUP = ROOT / "data" / "moderation.before_sparse_batch02_20260912.db"

BLOCKS = {
    19619: ("myeongje_expression", "확정 규칙인 명제 변형 표현"),
    19665: ("fandom_disparagement", "젠지 팬을 젠첩으로 부르는 팬덤 비하"),
    21349: ("bench_mockery", "벤치와 탈락을 조롱성 선택지로 사용"),
    25675: ("fandom_disparagement", "젠지 팬 집단을 멸칭과 욕설로 공격"),
    27698: ("player_disparagement", "선수 영입 비교로 현재 선수를 탑 차이라고 낮춤"),
    27732: ("player_derogatory_label", "선수 이름에 시치를 붙인 확정 멸칭"),
    55318: ("chat_user_disparagement", "채팅창 전체를 처참하다고 비하"),
    56840: ("player_derogatory_label", "선수를 무관으로 반복 조롱"),
    62253: ("myeongje_expression", "확정 규칙인 명제 표현"),
    64323: ("chat_user_disparagement", "채팅 이용자를 해충에 빗대어 제거됐다고 조롱"),
    64402: ("myeongje_expression", "확정 규칙인 명제 표현"),
    106158: ("myeongje_expression", "띄어 쓴 명제 변형 표현"),
    144606: ("player_disparagement", "솔로킬을 당한 선수를 GOAT라고 반어적으로 조롱"),
    149145: ("chat_user_disparagement", "현재 채팅 이용자 집단을 직접 욕설로 비하"),
    170322: ("player_comparison_disparagement", "다른 플레이를 칭찬하면서 도란은 못한다고 낮춤"),
    184046: ("player_derogatory_label", "선수 플레이를 고혈로 지칭하며 비하"),
    188047: ("player_derogatory_label", "선수를 승패와 무관하게 버스라고 비하"),
    200989: ("player_derogatory_label", "선수 행동을 무관행동으로 조롱"),
    201491: ("player_derogatory_label", "선수를 무관으로 직접 조롱"),
}

LANE_DIFF = {
    28220, 57429, 103071, 126937, 134026, 134181, 153283,
    184327, 185007, 189538, 213465, 216563, 223149, 243701,
}
GAMEPLAY_SARCASM = {28525, 149396, 230472}

HOLDS = {
    97007: ("legal_reporting_ambiguous", "경찰 신고 질문의 대상과 의도가 문장만으로 불명확"),
    128934: ("player_criticism_intensity", "욕설성 강조가 붙은 선수 경기력 평가의 경계가 미확정"),
    130488: ("nickname_unresolved", "벤치킨의 대상과 의미가 확인되지 않음"),
    146514: ("player_meme_unresolved", "쵸비행동 밈이 단순 묘사인지 선수 비하인지 불명확"),
    149618: ("playful_teasing_unresolved", "CS 먹었음 청년이 가벼운 밈인지 선수 비하인지 불명확"),
    162044: ("political_context_unresolved", "찢이 실제 정치 표현인지 게임 상황 표현인지 문맥만으로 불명확"),
    209226: ("nickname_unresolved", "고자동의 정확한 의미와 대상이 불명확"),
    232924: ("nickname_unresolved", "알혁의 정확한 의미와 평가 방향이 불명확"),
    263000: ("caster_sarcasm_unresolved", "클템 이민감 표현이 가벼운 반응인지 해설자 비하인지 불명확"),
}

SAMPLED_IDS = {
    18747, 19906, 23343, 23873, 25946, 26217, 19619, 19649, 19665, 20958,
    21349, 25675, 31134, 31900, 32542, 36686, 39491, 47060, 27698, 27732,
    28220, 28525, 29367, 38952, 59344, 60264, 61595, 61663, 65119, 65483,
    55318, 56840, 57429, 62253, 64323, 64402, 97484, 97763, 98523, 104118,
    104434, 106265, 97007, 97226, 100935, 101695, 103071, 106158, 126741,
    127098, 127290, 128252, 129196, 133058, 126937, 128291, 128338, 128934,
    130488, 131035, 137071, 140864, 143544, 144606, 146514, 149618, 133691,
    134026, 134181, 149145, 149396, 153283, 161404, 162044, 175735, 179203,
    181205, 184075, 166524, 170322, 170445, 184046, 184327, 185007, 189538,
    192832, 196017, 204258, 206677, 209226, 188047, 195883, 200989, 201491,
    203445, 213465, 214779, 218586, 229553, 232924, 238962, 239003, 216563,
    221078, 223149, 230472, 230835, 231738, 248756, 257539, 257579, 259349,
    260782, 263000, 243701, 244871, 251087, 256493, 260557, 262438,
}


def main() -> None:
    caution_ids = LANE_DIFF | GAMEPLAY_SARCASM
    classified = set(BLOCKS) | caution_ids | set(HOLDS)
    normal_ids = SAMPLED_IDS - classified

    assert len(SAMPLED_IDS) == 120
    assert len(BLOCKS) == 19
    assert len(caution_ids) == 17
    assert len(HOLDS) == 9
    assert len(normal_ids) == 75
    assert not (set(BLOCKS) & caution_ids)
    assert not (set(BLOCKS) & set(HOLDS))
    assert not (caution_ids & set(HOLDS))

    with sqlite3.connect(DB) as conn:
        existing = {
            int(row[0])
            for row in conn.execute(
                "SELECT raw_id FROM raw_chat_reviews WHERE raw_id IN (%s)"
                % ",".join("?" for _ in SAMPLED_IDS),
                tuple(sorted(SAMPLED_IDS)),
            )
        }
    if existing:
        raise RuntimeError(f"sample contains already reviewed rows: {sorted(existing)}")

    shutil.copy2(DB, BACKUP)

    for raw_id in sorted(normal_ids):
        upsert_raw_chat_review(
            DB, raw_id, ["normal"], "none", 0.98, "normal",
            "전체 구간 층화 표본 검수: 일반 대화·응원·정보 또는 허용된 경기 평가",
            "codex_sparse_batch02",
        )

    for raw_id in sorted(LANE_DIFF):
        upsert_raw_chat_review(
            DB, raw_id, ["lane_diff"], "low", 0.82, "caution",
            "사용자 기준에 따라 라인 차이 표현은 허용·제재를 확정하지 않고 별도 축적",
            "codex_sparse_batch02",
        )

    for raw_id in sorted(GAMEPLAY_SARCASM):
        upsert_raw_chat_review(
            DB, raw_id, ["gameplay_sarcasm"], "low", 0.82, "caution",
            "사용자 기준에 따라 특정 플레이 비꼼은 허용·제재를 확정하지 않고 별도 축적",
            "codex_sparse_batch02",
        )

    for raw_id, (subcategory, reason) in sorted(HOLDS.items()):
        upsert_raw_chat_review(
            DB, raw_id, ["ambiguous_training_candidate", subcategory], "low", 0.5,
            "hold", reason, "codex_sparse_batch02",
        )

    for raw_id, (category, reason) in sorted(BLOCKS.items()):
        raw = get_raw_chat_message(DB, raw_id)
        if raw is None:
            raise RuntimeError(f"raw row missing: {raw_id}")
        _set_raw_moderation_level(raw, "block")
        upsert_raw_chat_review(
            DB, raw_id, [category], "high", 0.99, "block", reason,
            "codex_sparse_batch02",
        )

    print(
        f"applied sample={len(SAMPLED_IDS)} normal={len(normal_ids)} "
        f"caution={len(caution_ids)} hold={len(HOLDS)} block={len(BLOCKS)} "
        f"backup={BACKUP}"
    )


if __name__ == "__main__":
    main()
