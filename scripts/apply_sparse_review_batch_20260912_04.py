#!/usr/bin/env python3
"""Apply a policy-focused sparse review batch across all DB ranges."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

from chat_cut.moderation_db import get_raw_chat_message, upsert_raw_chat_review
from chat_cut.mod_webapp import _set_raw_moderation_level


ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"
BACKUP = ROOT / "data" / "moderation.before_sparse_batch04_20260912.db"

BLOCKS = {
    19655: ("fandom_disparagement", "젠지 팬을 현실에서 만나면 무섭다고 일반화"),
    19773: ("fandom_disparagement", "젠지 팬 수가 적다고 웃으며 낮춤"),
    22432: ("fandom_disparagement", "특정 팀 팬 닉네임을 과학이라며 부정적으로 일반화"),
    22500: ("fandom_disparagement", "특정 팀 팬 닉네임 집단을 똥쪽 세력이라 비하"),
    43604: ("chat_user_disparagement", "채팅 이용자 집단을 저능아로 직접 비하"),
    63437: ("fandom_disparagement", "페이커 비판자 집단을 페까로 부르며 나가라고 공격"),
    64557: ("fandom_disparagement", "패배 뒤 젠지 팬이 어디 갔냐며 집단을 조롱"),
    65229: ("fandom_disparagement", "패배 뒤 젠지 팬이 어디 갔냐며 집단을 조롱"),
    66017: ("myeongje_expression", "명제견 변형으로 집단을 비하"),
    66221: ("fandom_disparagement", "그 팬들이 오열한다고 조롱"),
    98302: ("politics", "선수 이름에 확정 정치 멸칭 찢을 결합"),
    101447: ("chat_user_disparagement", "특정 주장을 하는 이용자를 충으로 묶어 비하"),
    104889: ("person_disparagement", "방송 출연 여성을 아줌마로 낮춰 부름"),
    127687: ("player_derogatory_label", "제카를 범인으로 지목"),
    130514: ("bench_mockery", "벤치킨 표현과 함께 나가라고 선수 공격"),
    131703: ("player_disparagement", "구마유시에게 욕설성 강조를 붙여 못한다고 공격"),
    134865: ("player_comparison_disparagement", "구버지는 도련님과 비교도 못 한다며 한 선수를 낮춤"),
    148434: ("gender_stereotype_disparagement", "여경 고정관념을 선수·챔피언 조롱에 사용"),
    149988: ("chat_user_disparagement", "이용자 집단을 틀딱으로 직접 비하"),
    160413: ("fandom_disparagement", "특정 선수 팬 집단의 태도를 위선으로 일반화"),
    166585: ("player_derogatory_label", "선수를 범인으로 지목"),
    174387: ("player_derogatory_label", "구마유시를 구버스로 반복 지칭"),
    180629: ("player_derogatory_label", "무관상혁 변형 표현"),
    180924: ("fandom_disparagement", "특정 팀 팬 전체를 지목해 나가라고 공격"),
    183156: ("player_derogatory_label", "구마유시를 구버스로 조롱"),
    183784: ("player_derogatory_label", "무관상혁·무상혁 변형 표현"),
    188286: ("player_derogatory_label", "선수를 범인으로 지목"),
    195959: ("player_derogatory_label", "특정 선수가 버스를 탄다고 간접 조롱"),
    201162: ("player_derogatory_label", "무관상혁 변형 표현"),
    201792: ("player_derogatory_label", "선수 행동을 무관행동으로 조롱"),
    204863: ("player_comparison_disparagement", "유관과 무관을 대비해 선수를 낮춤"),
    207408: ("fandom_disparagement", "특정 팬덤이 심술로 욕만 한다고 일반화"),
    213121: ("player_derogatory_label", "탑 선수가 고혈을 빤다고 비하"),
    218640: ("player_disparagement", "문맥상 실제 선수에게 개쳐못한다고 강하게 공격"),
    224723: ("player_disparagement", "시우에게 욕설성 강조를 붙여 못한다고 공격"),
    226192: ("player_disparagement", "시우와 루시드를 최악이라고 직접 공격"),
    247237: ("chat_user_disparagement", "다른 이용자의 인생이 그 모양이라고 비하"),
    253574: ("player_derogatory_label", "오너가 버스를 탔다고 비하"),
    255375: ("player_disparagement", "선수를 늙은이라고 부르며 다른 선수까지 함께 낮춤"),
    255440: ("sexual_objectification", "인물의 몸매를 성적으로 평가"),
    265147: ("fandom_disparagement", "도란 팬을 도맘으로 묶어 비꼼"),
}

GAMEPLAY_SARCASM = {204292}

HOLDS = {
    33193: ("generic_fandom_callout", "팬덤에 그만하라고만 한 표현의 비하 여부가 불명확"),
    64303: ("team_performance_ridicule", "팀 경기력 평가에 웃음거리라는 조롱이 붙은 경계가 미확정"),
    97616: ("player_report_ambiguous", "특정 선수 신고 언급은 아직 애매 기준"),
    128940: ("targetless_harsh_criticism", "개못하노의 대상이 생략됐고 강도 기준도 미확정"),
    150551: ("person_report_ambiguous", "타 BJ 신고 요구의 맥락과 의도가 불명확"),
    179794: ("nickname_unresolved", "무상이형의 정확한 별명 의미와 비하 여부가 불명확"),
    186933: ("generic_fandom_callout", "팬덤에 그만해 달라는 요청만으로 비하인지 불명확"),
    264041: ("person_exit_callout", "택용에게 안 나가냐고 한 표현의 대상과 조롱 강도가 불명확"),
}

SAMPLED_IDS = {
    18851, 19469, 19629, 19655, 19685, 19773, 19793, 22192, 22432, 22500,
    33193, 33356, 36018, 36286, 39405, 39790, 40569, 42925, 43604, 50282,
    55441, 55869, 63437, 64303, 64557, 65229, 66017, 66221, 66605, 69898,
    97616, 97845, 98302, 100349, 100390, 101447, 102367, 103505, 104889, 105411,
    127687, 128940, 130077, 130094, 130514, 131572, 131703, 132093, 132372, 133275,
    134865, 137572, 138726, 146566, 148434, 149308, 149988, 150551, 151993, 153428,
    160413, 166585, 167120, 174387, 179794, 180629, 180924, 183156, 183784, 186933,
    188286, 189042, 189581, 195959, 201162, 201792, 204292, 204863, 207408, 213121,
    218640, 218822, 219745, 219784, 221156, 221403, 223696, 224723, 226192, 238851,
    243316, 247237, 253574, 255375, 255440, 257006, 259668, 264041, 264170, 265147,
}


def main() -> None:
    classified = set(BLOCKS) | GAMEPLAY_SARCASM | set(HOLDS)
    normal_ids = SAMPLED_IDS - classified

    assert len(SAMPLED_IDS) == 100
    assert len(BLOCKS) == 41
    assert len(GAMEPLAY_SARCASM) == 1
    assert len(HOLDS) == 8
    assert len(normal_ids) == 50
    assert len(classified) == len(BLOCKS) + len(GAMEPLAY_SARCASM) + len(HOLDS)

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
            DB, raw_id, ["normal"], "none", 0.96, "normal",
            "전 구간 정책 탐색 표본: 게임 맥락·정보·응원 또는 허용된 경기력 평가",
            "codex_sparse_batch04",
        )

    for raw_id in sorted(GAMEPLAY_SARCASM):
        upsert_raw_chat_review(
            DB, raw_id, ["gameplay_sarcasm"], "low", 0.82, "caution",
            "사용자 기준에 따라 특정 플레이 비꼼은 허용·제재 미확정으로 별도 축적",
            "codex_sparse_batch04",
        )

    for raw_id, (subcategory, reason) in sorted(HOLDS.items()):
        upsert_raw_chat_review(
            DB, raw_id, ["ambiguous_training_candidate", subcategory], "low", 0.5,
            "hold", reason, "codex_sparse_batch04",
        )

    for raw_id, (category, reason) in sorted(BLOCKS.items()):
        raw = get_raw_chat_message(DB, raw_id)
        if raw is None:
            raise RuntimeError(f"raw row missing: {raw_id}")
        _set_raw_moderation_level(raw, "block")
        upsert_raw_chat_review(
            DB, raw_id, [category], "high", 0.99, "block", reason,
            "codex_sparse_batch04",
        )

    print(
        f"applied sample={len(SAMPLED_IDS)} normal={len(normal_ids)} "
        f"caution={len(GAMEPLAY_SARCASM)} hold={len(HOLDS)} "
        f"block={len(BLOCKS)} backup={BACKUP}"
    )


if __name__ == "__main__":
    main()
