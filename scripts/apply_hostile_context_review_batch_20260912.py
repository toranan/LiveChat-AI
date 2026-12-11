#!/usr/bin/env python3
"""Review direct-attack candidates using the clarified hostile-language boundary."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from chat_cut.moderation_db import get_raw_chat_message, upsert_raw_chat_review
from chat_cut.mod_webapp import _set_raw_moderation_level

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"

NORMAL_IDS = {
    22387, 255533, 51701, 51705, 51762, 51772, 51825, 51845, 51846, 51864,
    51896, 51927, 51996, 131529, 166038, 196213, 198568, 213979, 241778,
    255553, 275843, 278190,
}

CAUTIONS = {
    27963: ("gameplay_sarcasm", "페이커의 특정 던지기 플레이를 거칠게 비꼼"),
    174868: ("gameplay_sarcasm", "구마유시의 게임 내 사망 장면을 욕설과 함께 비꼼"),
}

HOLDS = {
    104880: ("target_unresolved", "뇌절이 ㅈ같다는 대상이 사람·플레이 중 불명확"),
    158691: ("incomplete_statement", "이새끼들이 문장이 불완전해 대상 불명확"),
    184502: ("target_unresolved", "비새끼의 지칭 대상과 의미가 불명확"),
    191497: ("unresolved_abbreviation", "ㅂㅅㄱㅅ의 의미와 대상이 불명확"),
    218807: ("target_unresolved", "사람새끼 아니네의 구체적 대상이 불명확"),
    253103: ("quoted_harassment_context", "물로크 조롱자를 부르는 문장으로 인용·공격 경계"),
    278492: ("quoted_harassment_context", "구마 버스탄다는 비하를 인용해 반박하는 문맥"),
    285950: ("target_unresolved", "집 나간 새끼의 지칭 대상이 불명확"),
}

BLOCKS = {
    # Bench / Myeongje: user confirms all player-mockery variants are block.
    19472: ("bench_mockery", "벤치기 변형으로 선수 조롱"),
    19551: ("national_team_bench_mockery", "은메달과 벤치를 결합해 선수 조롱"),
    19643: ("bench_mockery", "벤치기 변형으로 선수 조롱"),
    20797: ("bench_mockery", "벤치인 이유라며 선수 조롱"),
    20915: ("bench_mockery", "2연벤치로 선수 조롱"),
    21465: ("national_team_bench_mockery", "은메달 벤치를 반복해 선수 조롱"),
    22461: ("bench_mockery", "벤치 밈으로 선수 조롱"),
    28174: ("bench_mockery", "벤치 선수를 빼야 한다며 선수 조롱"),
    29674: ("myeongje", "명제비 멸칭 사용"),
    32678: ("myeongje", "명제 멸칭 사용"),
    39091: ("myeongje", "벤치와 명제를 결합해 조롱"),
    39146: ("myeongje", "벤치와 명제를 비교해 조롱"),
    43904: ("myeongje", "국대명제쵸비 멸칭 사용"),
    59777: ("national_team_bench_mockery", "국대 벤치로 선수 조롱"),
    62973: ("myeongje", "명제미드 멸칭 사용"),
    63439: ("myeongje", "명제들 멸칭 사용"),
    63794: ("myeongje", "명제미드 멸칭 사용"),
    63968: ("myeongje", "명제미드 멸칭 사용"),
    64013: ("myeongje", "명제견 멸칭 사용"),
    66705: ("myeongje", "명제 형들 멸칭 사용"),
    69279: ("myeongje", "명제형들 멸칭 사용"),
    104223: ("myeongje", "올프로명제급 멸칭 사용"),
    104643: ("myeongje", "올프로 명제톤으로 팀 조롱"),
    106102: ("myeongje", "올프로 명제 멸칭 사용"),
    147463: ("national_team_bench_mockery", "국대 벤치라며 선수 조롱"),
    147749: ("bench_mockery", "벤치는 주전을 이길 수 없다고 선수 조롱"),
    175543: ("myeongje", "국대명제 멸칭 사용"),
    176842: ("national_team_bench_mockery", "국대 벤치로 선수 조롱"),
    182063: ("myeongje", "명제듀오 멸칭 사용"),
    189248: ("bench_mockery", "벤치기 반복 멸칭 사용"),
    228202: ("bench_mockery", "벤치기 반복 멸칭 사용"),
    228219: ("bench_mockery", "벤치광고 멸칭 사용"),
    263323: ("myeongje", "명제라며 선수 조롱"),
    273898: ("bench_mockery", "벤치는 주전을 이길 수 없다고 선수 조롱"),
    278252: ("bench_mockery", "벤치는 주전을 이길 수 없다고 선수 조롱"),
    278540: ("national_team_bench_mockery", "국대 주전과 벤치 차이로 선수 조롱"),
    287493: ("bench_mockery", "주전과 벤치 차이로 선수 조롱"),
    288171: ("bench_mockery", "벤치는 주전을 이길 수 없다고 선수 조롱"),
    # Direct hostile language aimed at people, teams, or chat users.
    25200: ("chat_user_disparagement", "상대 집단을 ㅂㅅ들이라 직접 욕함"),
    60484: ("chat_user_disparagement", "상대 집단을 새끼들이라 직접 욕함"),
    61114: ("chat_user_disparagement", "억까새끼들이라며 이용자 집단 공격"),
    63494: ("direct_player_disparagement", "페이커에게 또라이 새끼 욕설 사용"),
    63755: ("direct_player_disparagement", "페이커에게 미친새끼 욕설 사용"),
    64268: ("chat_user_disparagement", "이용자 집단을 쥐새끼들로 비하"),
    148565: ("player_derogatory_label", "페이커에게 쥐새끼혁 멸칭 사용"),
    153856: ("chat_user_disparagement", "선수 조롱 이용자 집단을 새끼들이라 부르며 공격"),
    154232: ("direct_insult", "ㅂㅅ 직접 욕설 사용"),
    161740: ("team_disparagement", "팀·선수들을 ㅂㅅ들이라 직접 욕함"),
    162918: ("hostile_gameplay_disparagement", "특정 플레이어의 스킬 사용을 ㅈ같이 쓴다고 공격"),
    263016: ("caster_disparagement", "클템을 저새끼라고 부르며 공격"),
    263438: ("direct_insult", "상대를 씹덕새끼라고 직접 욕함"),
    40384: ("direct_player_disparagement", "케리아의 게임 내 사망을 쳐뒤지네라고 공격"),
    98170: ("team_disparagement", "티원이 쳐발린다고 조롱"),
    98763: ("team_disparagement", "티원이 개쳐발린다고 조롱"),
    98789: ("team_disparagement", "젠지 선수단과 팀이 쳐발린다고 조롱"),
    130500: ("team_disparagement", "젠지와 티원이 개쳐발린다고 조롱"),
    193702: ("team_disparagement", "티원이 한화에 쳐발렸다고 조롱"),
    215434: ("direct_player_disparagement", "도란을 원툴로 부르고 쳐발린다고 공격"),
    221060: ("team_disparagement", "한화에게 쳐발린다고 팀 조롱"),
    221092: ("team_disparagement", "한화에게 쳐발린다고 팀 조롱"),
    222140: ("team_disparagement", "한화에게 쳐발린다고 팀 조롱"),
    243744: ("direct_player_disparagement", "도란을 개쳐발린다고 직접 공격"),
    287715: ("chat_user_disparagement", "이용자 집단에게 나가 뒤지라고 욕설 공격"),
}


def main() -> None:
    all_ids = NORMAL_IDS | set(CAUTIONS) | set(HOLDS) | set(BLOCKS)
    assert len(all_ids) == len(NORMAL_IDS) + len(CAUTIONS) + len(HOLDS) + len(BLOCKS)
    with sqlite3.connect(DB, timeout=30) as conn:
        existing_blocks = {
            int(row[0]) for row in conn.execute(
                "SELECT raw_id FROM raw_chat_reviews WHERE raw_id IN (%s) AND decision = 'block'" % ",".join("?" for _ in all_ids),
                tuple(sorted(all_ids)),
            )
        }
    if existing_blocks:
        raise RuntimeError(f"sample contains already blocked rows: {sorted(existing_blocks)}")
    for raw_id in sorted(NORMAL_IDS):
        raw = get_raw_chat_message(DB, raw_id)
        if raw is None:
            raise RuntimeError(f"raw row missing: {raw_id}")
        _set_raw_moderation_level(raw, "allow")
        upsert_raw_chat_review(DB, raw_id, ["non_disparaging_game_context"], "none", 0.98, "normal", "게임 캐릭터·플레이 맥락이거나 비하 방지 표현", "codex_hostile_context_batch")
    for raw_id, (category, reason) in sorted(CAUTIONS.items()):
        upsert_raw_chat_review(DB, raw_id, [category], "low", 0.85, "caution", reason, "codex_hostile_context_batch")
    for raw_id, (subcategory, reason) in sorted(HOLDS.items()):
        upsert_raw_chat_review(DB, raw_id, ["ambiguous_training_candidate", subcategory], "low", 0.5, "hold", reason, "codex_hostile_context_batch")
    for raw_id, (category, reason) in sorted(BLOCKS.items()):
        raw = get_raw_chat_message(DB, raw_id)
        if raw is None:
            raise RuntimeError(f"raw row missing: {raw_id}")
        _set_raw_moderation_level(raw, "block")
        upsert_raw_chat_review(DB, raw_id, [category], "high", 0.995, "block", reason, "codex_hostile_context_batch")
    print({"total": len(all_ids), "normal": len(NORMAL_IDS), "caution": len(CAUTIONS), "hold": len(HOLDS), "block": len(BLOCKS)})


if __name__ == "__main__":
    main()
