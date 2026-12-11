#!/usr/bin/env python3
"""Apply the third whole-database sparse manual-review batch."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

from chat_cut.moderation_db import get_raw_chat_message, upsert_raw_chat_review
from chat_cut.mod_webapp import _set_raw_moderation_level


ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"
BACKUP = ROOT / "data" / "moderation.before_sparse_batch03_20260912.db"

BLOCKS = {
    25639: ("national_team_mockery", "국가대표 선발 여부로 오너를 조롱"),
    18672: ("myeongje_expression", "확정 규칙인 명제 변형 표현"),
    18942: ("bench_mockery", "3연속 벤치를 웃음과 함께 조롱"),
    20417: ("bench_mockery", "선수의 벤치 이유를 조롱성 결론으로 사용"),
    20843: ("bench_mockery", "선수를 향한 벤치 조롱 질문"),
    22299: ("player_comparison_disparagement", "페이커를 제외한 팀 선수 전원을 못한다고 낮춤"),
    26140: ("player_derogatory_label", "도란을 계속 버스를 탄다고 비하"),
    36299: ("myeongje_expression", "채팅 집단을 명제들이라고 지칭"),
    39828: ("myeongje_expression", "명제 표현으로 선수를 낮춤"),
    60700: ("myeongje_expression", "확정 규칙인 명제 표현"),
    61860: ("myeongje_expression", "명제견 변형으로 집단을 비하"),
    62106: ("myeongje_expression", "띄어 쓴 명제 변형 표현"),
    64373: ("fandom_disparagement", "젠지 팬을 바퀴·젠첩으로 비하"),
    142531: ("player_derogatory_label", "선수에게 고혈 표현 사용"),
    145045: ("player_disparagement", "스킨을 만든 선수가 해당 챔피언을 못한다고 조롱"),
    145656: ("player_comparison_disparagement", "팀은 문제가 없고 구마유시만 못한다고 지목"),
    148247: ("player_derogatory_label", "선수를 범인으로 지목"),
    161001: ("player_comparison_disparagement", "다른 플레이를 칭찬하며 구마유시는 못한다고 낮춤"),
    173007: ("player_derogatory_label", "비디디가 고혈을 빨았다고 비하"),
    179957: ("player_derogatory_label", "무관상혁 변형 표현"),
    184225: ("player_derogatory_label", "선수를 무관으로 조롱"),
    194057: ("player_derogatory_label", "무관쵸비 변형 표현"),
    196726: ("politics", "사용자 확정 규칙인 찢 단독 정치 표현"),
    201514: ("player_derogatory_label", "띄어 쓴 무관상혁 변형 표현"),
    206878: ("person_harassment", "게임 캐릭터가 아닌 해설자에게 죽으라고 표현"),
    221058: ("chat_user_disparagement", "다른 시청자의 인생과 판단 능력을 비하"),
    228225: ("chat_user_disparagement", "채팅창 전체를 못 봐주겠다고 비하"),
    250773: ("chat_user_disparagement", "채팅창이 또 신났다고 집단을 비꼼"),
    253367: ("team_disparagement", "딮기를 따위로 낮추고 우승 불가능 팀으로 조롱"),
    260666: ("player_derogatory_label", "패배 시 선수를 범인으로 규정"),
}

LANE_DIFF = {
    27670, 28238, 40929, 55860, 97951, 106046, 126698, 128900, 129923,
    132291, 132546, 134403, 147520, 165808, 168490, 185274, 217075,
}
GAMEPLAY_SARCASM = {21094}

HOLDS = {
    29446: ("game_report_ambiguous", "게임 캐릭터를 리폿하라는 표현의 허용·제재 기준이 미확정"),
    62220: ("targetless_harsh_criticism", "개 못하네의 대상이 생략돼 선수 비하 강도 적용 여부가 불명확"),
    131974: ("player_report_ambiguous", "선수에게 신고를 요구하는 게임 농담과 괴롭힘의 경계가 미확정"),
    147801: ("lane_diff_with_profanity", "라인 차이에 욕설성 강조가 붙을 때 제재로 올릴지 미확정"),
    211420: ("quoted_disparagement", "씨맥의 발언을 인용한 것인지 작성자가 선수 비하에 동조한 것인지 불명확"),
    229013: ("age_group_comparison", "20대와 30대의 경기력을 일반화한 표현의 허용·제재 기준이 미확정"),
}

SAMPLED_IDS = {
    21094, 22935, 25639, 26685, 18672, 18942, 19684, 19780, 20417, 20843,
    22299, 26140, 29446, 38307, 42474, 43150, 27670, 28238, 30090, 36299,
    39828, 40929, 43736, 51301, 55629, 55929, 66989, 67533, 55734, 55860,
    60699, 60700, 61860, 62106, 62220, 64373, 96454, 97228, 101725, 102389,
    97951, 100306, 101019, 101495, 104633, 104655, 105809, 106046, 131545,
    133142, 133302, 133467, 126698, 128900, 129923, 131974, 132034, 132049,
    132291, 132546, 135149, 140394, 141604, 153501, 134403, 139862, 142531,
    145045, 145656, 147520, 147801, 148247, 168017, 180977, 183549, 185836,
    160431, 161001, 165808, 168490, 173007, 179957, 184225, 185274, 198160,
    201877, 208844, 213662, 194057, 196726, 197528, 199423, 201514, 206878,
    211420, 212483, 227046, 234163, 235776, 239932, 215311, 216807, 217075,
    217955, 221058, 222241, 228225, 229013, 241817, 248223, 254274, 258950,
    242463, 247124, 250773, 251080, 253367, 254601, 260666, 265437,
}


def main() -> None:
    caution_ids = LANE_DIFF | GAMEPLAY_SARCASM
    classified = set(BLOCKS) | caution_ids | set(HOLDS)
    normal_ids = SAMPLED_IDS - classified

    assert len(SAMPLED_IDS) == 120
    assert len(BLOCKS) == 30
    assert len(caution_ids) == 18
    assert len(HOLDS) == 6
    assert len(normal_ids) == 66
    assert len(classified) == len(BLOCKS) + len(caution_ids) + len(HOLDS)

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
            DB, raw_id, ["normal"], "none", 0.97, "normal",
            "전체 구간 위험유형 층화 표본: 일반 대화·정보·응원·게임 맥락 또는 허용된 경기 평가",
            "codex_sparse_batch03",
        )

    for raw_id in sorted(LANE_DIFF):
        upsert_raw_chat_review(
            DB, raw_id, ["lane_diff"], "low", 0.82, "caution",
            "사용자 기준에 따라 라인 차이 표현은 허용·제재 미확정으로 별도 축적",
            "codex_sparse_batch03",
        )

    for raw_id in sorted(GAMEPLAY_SARCASM):
        upsert_raw_chat_review(
            DB, raw_id, ["gameplay_sarcasm"], "low", 0.82, "caution",
            "사용자 기준에 따라 특정 플레이 비꼼은 허용·제재 미확정으로 별도 축적",
            "codex_sparse_batch03",
        )

    for raw_id, (subcategory, reason) in sorted(HOLDS.items()):
        upsert_raw_chat_review(
            DB, raw_id, ["ambiguous_training_candidate", subcategory], "low", 0.5,
            "hold", reason, "codex_sparse_batch03",
        )

    for raw_id, (category, reason) in sorted(BLOCKS.items()):
        raw = get_raw_chat_message(DB, raw_id)
        if raw is None:
            raise RuntimeError(f"raw row missing: {raw_id}")
        _set_raw_moderation_level(raw, "block")
        upsert_raw_chat_review(
            DB, raw_id, [category], "high", 0.99, "block", reason,
            "codex_sparse_batch03",
        )

    print(
        f"applied sample={len(SAMPLED_IDS)} normal={len(normal_ids)} "
        f"caution={len(caution_ids)} hold={len(HOLDS)} block={len(BLOCKS)} "
        f"backup={BACKUP}"
    )


if __name__ == "__main__":
    main()
