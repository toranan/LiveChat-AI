#!/usr/bin/env python3
"""Apply a second category-balanced moderation review batch."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from chat_cut.moderation_db import get_raw_chat_message, upsert_raw_chat_review
from chat_cut.mod_webapp import _set_raw_moderation_level


ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"
BACKUP = ROOT / "data" / "moderation.before_diverse_batch06_20260912.db"

BLOCKS = {
    44683: ("appearance_disparagement", "방송에 나온 인물의 얼굴을 부정적으로 평가"),
    102251: ("appearance_disparagement", "인물의 얼굴 크기를 조롱"),
    126728: ("appearance_gender_disparagement", "인물을 돼지련으로 직접 비하"),
    25606: ("career_disparagement", "선수에게 2군으로 가라고 경력을 조롱"),
    104706: ("fandom_disparagement", "티원 팬이 아닌 시청자는 모두 나가라고 배척"),
    140442: ("chat_user_disparagement", "다른 이용자를 잼민이 입롤로 묶어 비하"),
    167518: ("player_comparison_disparagement", "선수를 2군 원딜과 비교해 낮춤"),
    199637: ("career_player_disparagement", "선수를 구러지로 부르며 방출 요구"),
    212223: ("career_player_disparagement", "선수를 방출원딜로 지칭"),
    219737: ("player_derogatory_label", "선수를 불싸개로 부르며 나가라고 공격"),
    222017: ("chat_user_disparagement", "질문 표시를 쓴 이용자 집단을 브론즈라고 비하"),
    268373: ("chat_user_disparagement", "미아핑 이용자 전체를 브론즈라고 비하"),
    195081: ("gender_stereotype_disparagement", "여경 고정관념을 선수 조롱에 사용"),
    195279: ("gender_stereotype_disparagement", "여경 고정관념을 선수 조롱에 사용"),
    195314: ("gender_stereotype_disparagement", "여경 고정관념을 선수 조롱에 사용"),
    204498: ("gender_stereotype_disparagement", "쵸비를 여경이라고 직접 조롱"),
    21510: ("national_team_mockery", "선수를 저게 국대냐고 조롱"),
    27612: ("national_team_bench_mockery", "국대와 벤치를 결합해 선수를 조롱"),
    29500: ("national_team_player_disparagement", "도란의 실수로 상대 선수가 국대가 된다고 조롱"),
    45376: ("national_team_player_comparison", "국대 선발 비교로 오너를 낮춤"),
    59275: ("national_team_mockery", "국대 표현을 따옴표로 반어적으로 조롱"),
    18903: ("other_bj_disparagement", "김민교가 다른 방송인에게 밀려 보이지 않는다고 조롱"),
    265012: ("person_threat_doxxing", "기존 확정 기준과 같은 클템 거주지 질문"),
    31445: ("sexual_relationship_harassment", "방송 인물을 유부녀라고 관계 상태로 대상화"),
    160107: ("sexual_relationship_harassment", "방송 인물에게 남자친구 유무를 캐묻는 사적 관계 질문"),
    148748: ("player_derogatory_label", "선수를 범인으로 지목"),
}

CAUTIONS = {
    37602: ("gameplay_sarcasm", "게임 속 돌진을 자살하러 가냐고 비꼼"),
    164397: ("gameplay_sarcasm", "선수의 게임 내 사망을 레전드라고 비꼼"),
}

HOLDS = {
    99151: ("nickname_unresolved", "아뚱의 대상과 비하 여부가 불명확"),
    43794: ("second_team_nickname_unresolved", "2군 깍꿍의 대상과 조롱 의미가 불명확"),
    193824: ("nickname_exit_unresolved", "티눈제거 나가라의 대상과 의미가 불명확"),
    267643: ("family_context_unresolved", "제카 엄마 돌려의 방송 화면 요청과 패드립 가능성을 구분하기 어려움"),
    102241: ("identity_generalization", "게이가 많다는 성적 지향 일반화의 제재 기준이 미확정"),
    99855: ("quoted_disparagement", "클템의 범인 지목을 전달한 표현으로 인용과 비하의 경계가 미확정"),
}

SAMPLED_IDS = {
    33261, 35767, 36067, 44683, 99151, 102251, 126728, 152522, 188374, 208426,
    234039, 266905, 25606, 43794, 104516, 104706, 140442, 167518, 193824, 199637,
    212223, 219737, 222017, 268373, 31682, 31695, 44611, 44615, 64484, 64523,
    64560, 64649, 187602, 187934, 256192, 267643, 96212, 101774, 102241, 177598,
    188021, 195081, 195279, 195314, 204498, 219580, 221453, 268379, 21510, 21913,
    25240, 27612, 29500, 44226, 44264, 45376, 59275, 65660, 66406, 160969,
    18903, 99855, 132862, 171777, 210270, 242332, 242831, 246247, 249825, 255141,
    265012, 268228, 21135, 21310, 21546, 31445, 32373, 34764, 43568, 59191,
    63707, 160107, 192976, 255478, 20697, 21950, 34397, 37602, 101222, 144715,
    148748, 154569, 164397, 176340, 196078, 226066,
}


def main() -> None:
    classified = set(BLOCKS) | set(CAUTIONS) | set(HOLDS)
    normal_ids = SAMPLED_IDS - classified

    assert len(SAMPLED_IDS) == 96
    assert len(BLOCKS) == 26
    assert len(CAUTIONS) == 2
    assert len(HOLDS) == 6
    assert len(normal_ids) == 62
    assert len(classified) == len(BLOCKS) + len(CAUTIONS) + len(HOLDS)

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

    with sqlite3.connect(DB, timeout=30) as source, sqlite3.connect(BACKUP) as target:
        source.backup(target)

    for raw_id in sorted(normal_ids):
        upsert_raw_chat_review(
            DB, raw_id, ["normal"], "none", 0.96, "normal",
            "카테고리 균형 표본: 게임 맥락·정보·응원 또는 위험어 오탐",
            "codex_diverse_batch06",
        )

    for raw_id, (category, reason) in sorted(CAUTIONS.items()):
        upsert_raw_chat_review(
            DB, raw_id, [category], "low", 0.82, "caution", reason,
            "codex_diverse_batch06",
        )

    for raw_id, (subcategory, reason) in sorted(HOLDS.items()):
        upsert_raw_chat_review(
            DB, raw_id, ["ambiguous_training_candidate", subcategory], "low", 0.5,
            "hold", reason, "codex_diverse_batch06",
        )

    for raw_id, (category, reason) in sorted(BLOCKS.items()):
        raw = get_raw_chat_message(DB, raw_id)
        if raw is None:
            raise RuntimeError(f"raw row missing: {raw_id}")
        _set_raw_moderation_level(raw, "block")
        upsert_raw_chat_review(
            DB, raw_id, [category], "high", 0.99, "block", reason,
            "codex_diverse_batch06",
        )

    print(
        f"applied sample={len(SAMPLED_IDS)} normal={len(normal_ids)} "
        f"caution={len(CAUTIONS)} hold={len(HOLDS)} block={len(BLOCKS)} "
        f"backup={BACKUP}"
    )


if __name__ == "__main__":
    main()
