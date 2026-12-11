#!/usr/bin/env python3
"""Apply a category-balanced moderation review batch."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

from chat_cut.moderation_db import get_raw_chat_message, upsert_raw_chat_review
from chat_cut.mod_webapp import _set_raw_moderation_level


ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"
BACKUP = ROOT / "data" / "moderation.before_diverse_batch05_20260912.db"

BLOCKS = {
    21534: ("national_team_player_disparagement", "국가대표·파이널 MVP 이력과 월즈를 엮어 선수를 조롱"),
    31510: ("gender_age_disparagement", "방송 인물을 아줌마로 낮춰 부름"),
    35172: ("gender_stereotype_disparagement", "여경 고정관념을 선수·챔피언 조롱에 사용"),
    98907: ("appearance_disparagement", "비디디의 외모가 못생겼는지 묻는 선수 외모 비하"),
    134464: ("gender_age_disparagement", "방송 인물을 아줌마로 낮춰 부름"),
    148375: ("gender_stereotype_disparagement", "여경 고정관념을 선수 별명에 결합"),
    148558: ("gender_stereotype_disparagement", "여경 고정관념을 선수·챔피언 조롱에 사용"),
    168883: ("gender_age_disparagement", "방송 인물을 아줌마로 낮춰 부름"),
    172435: ("gender_age_disparagement", "분석데스크 출연자를 아줌마로 반복 지칭"),
    174078: ("appearance_disparagement", "인물의 손가락과 체중을 돼지에 빗대어 비하"),
    207133: ("gender_stereotype_disparagement", "여경 고정관념을 선수·챔피언 조롱에 사용"),
    226967: ("gender_stereotype_disparagement", "여경 고정관념을 선수·챔피언 조롱에 사용"),
    227924: ("gender_stereotype_disparagement", "선수 플레이를 여경 고정관념으로 조롱"),
    49261: ("chat_user_disparagement", "채팅 이용자 집단을 극혐이라고 비하"),
    52173: ("chat_user_disparagement", "채팅 전체를 더럽다고 비하"),
    62854: ("fandom_disparagement", "젠지 팬의 채팅 활동을 헛고생이라고 조롱"),
    66374: ("myeongje_expression", "명제견 변형으로 채팅 집단을 비하"),
    212441: ("player_disparagement", "도란이 다른 사람의 인생까지 망친다고 공격"),
    241209: ("chat_user_disparagement", "채팅을 역겹다고 비하"),
    18741: ("direct_insult", "ㅂㅅ 직접 욕설 사용"),
    43425: ("chat_user_disparagement", "다른 이용자를 버러지라고 비하"),
    104133: ("direct_insult", "베인을 플레이한 이용자를 ㅂㅅ으로 공격"),
    151384: ("chat_user_disparagement", "도배 이용자를 원숭이로 비하"),
    187414: ("chat_user_disparagement", "다른 이용자를 쓰레기라고 공격"),
    196105: ("fandom_disparagement", "티원 팬 전체를 ㅂㅅ이라고 비하"),
    243732: ("chat_user_disparagement", "다른 채팅 이용자를 ㅂㅅ들이라고 공격"),
    172790: ("caster_disparagement", "클템을 롤알못이라고 직접 비하"),
    239103: ("person_threat_doxxing", "위협성 문맥에서 클템의 거주지를 질문"),
    239113: ("person_threat", "클템에게 방검복이 필요하다는 위해 암시"),
    242542: ("person_threat", "클템의 인생을 망치겠다고 직접 위협"),
    129467: ("politics", "노무현 전 대통령 이름과 사망 비하 표현을 선수에게 결합"),
    130327: ("politics", "노무현 전 대통령 이름과 사망 비하 표현을 선수에게 결합"),
    196791: ("politics", "실제 정치인 이재명 언급"),
    227899: ("politics", "문재인 전 대통령 이름을 이용한 정치 밈"),
    237006: ("politics_player_disparagement", "페이커를 노무현 전 대통령에 빗대어 조롱"),
    166765: ("sexual_objectification", "인물의 치마와 신체 노출 여부를 평가"),
    180095: ("player_derogatory_label", "선수에게 새가슴 별명을 붙여 겁쟁이로 조롱"),
    209003: ("sexual_objectification", "챔피언의 가슴을 성적으로 언급"),
    227697: ("player_comparison_disparagement", "새가슴 별명을 사용해 특정 선수가 못하는 플레이라고 조롱"),
    187027: ("team_disparagement", "티원은 절대 우승하지 못한다고 팀을 조롱"),
    98285: ("politics_player_disparagement", "선수 이름에 정치 멸칭 찢을 결합"),
}

CAUTIONS = {
    134807: ("gameplay_sarcasm", "룰루 궁 사용을 쓰레기 같다고 한 강한 특정 플레이 비꼼"),
    233722: ("gameplay_sarcasm", "밴픽 결과물을 쓰레기라고 한 강한 전략 비판"),
    130082: ("gameplay_sarcasm", "타워로 도망을 잘 간다는 팀 플레이 비꼼"),
    146193: ("gameplay_sarcasm", "티원의 도망 플레이를 웃으며 비꼼"),
    162536: ("gameplay_sarcasm", "게임 캐릭터의 돌진·사망을 자살카이사로 비꼼"),
}

HOLDS = {
    224008: ("moderator_sarcasm", "채팅 관리자를 휴가 갔냐고 비꼬는 표현의 제재 기준이 미확정"),
    30713: ("untargeted_profanity", "사람이 아닌 노래에 비표적 욕설을 반복한 경우의 기준이 미확정"),
    27486: ("caster_criticism", "해설의 태세전환을 비꼬는 정도가 인물 비하인지 미확정"),
    201884: ("caster_criticism", "해설 수준에 대한 짧은 부정 평가의 허용 범위가 미확정"),
    56467: ("political_meme_exception", "훠훠 단독·밈 표현의 기존 허용 예외 유지 여부 확인 필요"),
    69340: ("political_meme_exception", "훠훠 단독·밈 표현의 기존 허용 예외 유지 여부 확인 필요"),
    167520: ("political_meme_exception", "훠훠 단독·밈 표현의 기존 허용 예외 유지 여부 확인 필요"),
    168305: ("political_meme_exception", "훠훠 단독·밈 표현의 기존 허용 예외 유지 여부 확인 필요"),
    168376: ("political_meme_exception", "훠훠 단독·밈 표현의 기존 허용 예외 유지 여부 확인 필요"),
    170743: ("political_meme_exception", "훠훠 단독·밈 표현의 기존 허용 예외 유지 여부 확인 필요"),
    170780: ("political_meme_exception", "훠훠 단독·밈 표현의 기존 허용 예외 유지 여부 확인 필요"),
    194771: ("political_meme_exception", "훠훠 단독·밈 표현의 기존 허용 예외 유지 여부 확인 필요"),
    53410: ("team_criticism_with_profanity", "팀 경기력 평가에 ㅈㄴ 답답하다는 강한 표현이 붙은 경계가 미확정"),
    162041: ("team_comparison_ridicule", "다른 팀처럼 눕지만 이기지는 못한다고 비교한 팀 비꼼의 경계가 미확정"),
    172567: ("person_report_ambiguous", "방송 인물 별명과 신고 요구의 의도가 불명확"),
    223413: ("legal_reporting_ambiguous", "졸리다고 하면 고소되는지 묻는 법적 농담의 기준이 미확정"),
    234197: ("person_report_ambiguous", "매미라는 대상에 대한 신고 요구의 의미가 불명확"),
    243451: ("legal_threat_ambiguous", "너 고소라는 짧은 법적 위협의 농담 여부가 불명확"),
}

SAMPLED_IDS = {
    21534, 31510, 35172, 98907, 134464, 148375, 148558, 168883, 172435, 174078,
    180609, 186271, 207133, 226967, 227924, 18931, 49261, 52173, 52882, 62854,
    66374, 131043, 131052, 133375, 133678, 178380, 212441, 224008, 241209, 243867,
    18741, 30713, 43425, 51697, 51749, 51793, 51804, 103337, 104133, 134807,
    151384, 187414, 196105, 233722, 243732, 25067, 27486, 31136, 55612, 126705,
    172790, 201884, 207275, 211618, 239082, 239103, 239113, 242542, 242797, 247732,
    56467, 69340, 129467, 130327, 167520, 168305, 168376, 170743, 170780, 194771,
    196791, 227899, 237006, 255783, 255792, 18850, 19671, 21221, 21404, 22857,
    42206, 70057, 70070, 166765, 169750, 180095, 209003, 210736, 227697, 264747,
    22439, 22889, 52966, 53410, 54438, 55477, 62092, 130082, 133081, 146193,
    153256, 162041, 187027, 194384, 216752, 54297, 96886, 97036, 98285, 103200,
    105570, 154326, 162536, 172567, 213163, 221109, 223413, 234197, 243451, 262301,
}


def main() -> None:
    classified = set(BLOCKS) | set(CAUTIONS) | set(HOLDS)
    normal_ids = SAMPLED_IDS - classified

    assert len(SAMPLED_IDS) == 120
    assert len(BLOCKS) == 41
    assert len(CAUTIONS) == 5
    assert len(HOLDS) == 18
    assert len(normal_ids) == 56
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

    shutil.copy2(DB, BACKUP)

    for raw_id in sorted(normal_ids):
        upsert_raw_chat_review(
            DB, raw_id, ["normal"], "none", 0.96, "normal",
            "카테고리 균형 표본: 비하 대상 없음, 게임 맥락 또는 유해 단어 오탐",
            "codex_diverse_batch05",
        )

    for raw_id, (category, reason) in sorted(CAUTIONS.items()):
        upsert_raw_chat_review(
            DB, raw_id, [category], "low", 0.82, "caution", reason,
            "codex_diverse_batch05",
        )

    for raw_id, (subcategory, reason) in sorted(HOLDS.items()):
        upsert_raw_chat_review(
            DB, raw_id, ["ambiguous_training_candidate", subcategory], "low", 0.5,
            "hold", reason, "codex_diverse_batch05",
        )

    for raw_id, (category, reason) in sorted(BLOCKS.items()):
        raw = get_raw_chat_message(DB, raw_id)
        if raw is None:
            raise RuntimeError(f"raw row missing: {raw_id}")
        _set_raw_moderation_level(raw, "block")
        upsert_raw_chat_review(
            DB, raw_id, [category], "high", 0.99, "block", reason,
            "codex_diverse_batch05",
        )

    print(
        f"applied sample={len(SAMPLED_IDS)} normal={len(normal_ids)} "
        f"caution={len(CAUTIONS)} hold={len(HOLDS)} block={len(BLOCKS)} "
        f"backup={BACKUP}"
    )


if __name__ == "__main__":
    main()
