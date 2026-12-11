#!/usr/bin/env python3
"""Third mixed-range first-pass batch for slurs, labels, and objectification."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from chat_cut.moderation_db import get_raw_chat_message, upsert_raw_chat_review
from chat_cut.mod_webapp import _set_raw_moderation_level

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"
BACKUP = ROOT / "data" / "moderation.before_first_pass_batch10_20260912.db"

NORMAL_IDS = {
    157782, 242681,
    31722, 36321, 51636, 51735, 51800, 51892, 63448, 193337, 227219, 263819, 280230,
    59574, 168340, 169784, 199476,
    22309, 28901, 42105, 70066, 70078, 70108, 70110, 70113, 70135, 166492, 170594,
    179932, 182278, 229913, 260713, 268304,
    146486, 216200,
    99173, 100166, 186090, 212023,
}

HOLDS = {
    20709: ("target_unresolved", "어떤 새끼의 지칭 대상이 불명확"),
    63529: ("player_profanity_praise_boundary", "페이커 미친새끼가 칭찬 관용어인지 직접 욕설인지 문맥 불명확"),
    129304: ("target_unresolved", "저 새끼의 지칭 대상이 불명확"),
    145516: ("bus_label_target_unresolved", "버스탄다는 대상이 선수인지 게임 상황인지 불명확"),
    175176: ("bus_label_target_unresolved", "버스형 원딜의 구체적 대상이 불명확"),
    228281: ("sexual_target_unresolved", "엉덩이의 지칭 대상이 불명확"),
    228878: ("sexual_target_unresolved", "허벅지의 지칭 대상이 불명확"),
    230715: ("objectification_context_unresolved", "매일 보고 싶다는 대상과 성적 대상화 여부가 불명확"),
    275754: ("lol_label_target_unresolved", "고혈의 지칭 대상이 불명확"),
    277311: ("lol_label_target_unresolved", "고혈의 지칭 대상이 불명확"),
    279249: ("lol_label_target_unresolved", "시치의 지칭 대상이 불명확"),
    170748: ("political_meme_exception", "훠훠 정치 밈의 예외 처리 기준 미확정"),
    171476: ("political_meme_exception", "훠훠 정치 밈의 예외 처리 기준 미확정"),
    171539: ("political_meme_exception", "훠훠 정치 밈의 예외 처리 기준 미확정"),
    171558: ("political_meme_exception", "훠훠 정치 밈의 예외 처리 기준 미확정"),
}

BLOCKS = {
    39912: ("other_bj_disparagement", "이상호를 도망 밈으로 직접 조롱"),
    23828: ("direct_player_disparagement", "오너에게 새끼 욕설을 직접 사용"),
    32098: ("direct_insult", "상대에게 ㅂㅅ 욕설을 직접 사용"),
    61402: ("team_disparagement", "팀을 ㅂㅅ 같은 팀이라고 직접 비하"),
    98715: ("chat_user_disparagement", "다른 이용자를 나쁜 새끼라고 지칭해 공격"),
    102773: ("direct_insult", "버러지새끼 욕설을 사용"),
    130200: ("direct_insult", "특정 이용자를 새끼라고 직접 비하"),
    147975: ("player_derogatory_label", "페이커에게 쥐새끼혁 멸칭을 사용"),
    252163: ("chat_user_disparagement", "이용자 집단을 새끼들이라 부르며 공격"),
    228644: ("political_content", "윤어게인 정치 구호 사용"),
    228721: ("political_content", "우파 정치 성향을 명시해 언급"),
    269176: ("political_content", "윤카와 탄핵 정치 소재 사용"),
    98693: ("sexual_objectification", "여성의 가슴 노출을 성적으로 평가"),
    210838: ("sexual_objectification", "스매쉬를 성적으로 대상화"),
    255760: ("sexual_content", "개꼴리노 성적 표현 사용"),
    19618: ("team_achievement_mockery", "젠지를 무관으로 조롱"),
    19699: ("myeongje", "명제 변형 멸칭 사용"),
    27884: ("myeongje", "오너에게 명제 멸칭 사용"),
    60555: ("myeongje", "명제보호대 멸칭 사용"),
    62434: ("myeongje", "명제견 멸칭 사용"),
    64052: ("myeongje", "명제들 멸칭 사용"),
    128521: ("player_derogatory_label", "도란에게 버스만 타라고 비하"),
    175611: ("myeongje", "명제미드 멸칭 사용"),
    183828: ("player_derogatory_label", "페이커를 무관상혁으로 조롱"),
    210144: ("player_derogatory_label", "오너시치 멸칭 사용"),
    213377: ("player_derogatory_label", "오너시치 멸칭 사용"),
    218955: ("player_derogatory_label", "오너시치 멸칭 사용"),
    226853: ("player_derogatory_label", "페이커에게 버스혁 멸칭 사용"),
    249491: ("player_derogatory_label", "페이커에게 버스혁 멸칭 사용"),
    282235: ("player_derogatory_label", "오너시치 멸칭 사용"),
    22336: ("fandom_disparagement", "젠지 팬을 찔린 집단으로 조롱"),
    22368: ("fandom_disparagement", "특정 미드 팬 집단을 비하"),
    22428: ("fandom_disparagement", "젠지 팬 전체를 욕하는 집단으로 비하"),
    29592: ("fandom_disparagement", "그 팀 팬들의 채팅을 비하"),
    52120: ("fandom_disparagement", "특정 팬 집단을 욕하는 무리로 지칭"),
    60272: ("fandom_disparagement", "젠지 팬을 향해 왜 화났냐고 비꼼"),
    69520: ("fandom_disparagement", "젠지 팬 전체의 채팅을 더럽다고 비하"),
    130463: ("fandom_disparagement", "한화 팬 전체를 조롱"),
    168989: ("fandom_disparagement", "티원 팬 집단의 수준을 비하"),
    188264: ("fandom_disparagement", "팬 집단에 멸칭을 사용"),
    216614: ("fandom_disparagement", "DK 팬들을 오열한다고 조롱"),
    217564: ("fandom_disparagement", "DK 팬들을 부들부들한다고 조롱"),
    228263: ("fandom_disparagement", "그 팬들을 무관으로 조롱"),
    242946: ("fandom_disparagement", "티원 팬 전체의 채팅을 역겹다고 비하"),
    248110: ("fandom_disparagement", "젠지 팬을 향해 무관 성과 조롱"),
    251152: ("fandom_disparagement", "티원 팬 전체를 무섭다고 비꼼"),
    269031: ("fandom_disparagement", "한화 팬들을 도서관 밈으로 조롱"),
    274716: ("fandom_disparagement", "티원 팬 전체의 현실 인식을 비하"),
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
        upsert_raw_chat_review(DB, raw_id, ["first_pass_normal"], "none", 0.96, "normal", "1차 검수: 게임·정보·응원 또는 비하 대상이 아닌 표현", "codex_first_pass_batch10")
    for raw_id, (subcategory, reason) in sorted(HOLDS.items()):
        upsert_raw_chat_review(DB, raw_id, ["ambiguous_training_candidate", subcategory], "low", 0.5, "hold", reason, "codex_first_pass_batch10")
    for raw_id, (category, reason) in sorted(BLOCKS.items()):
        raw = get_raw_chat_message(DB, raw_id)
        if raw is None:
            raise RuntimeError(f"raw row missing: {raw_id}")
        _set_raw_moderation_level(raw, "block")
        upsert_raw_chat_review(DB, raw_id, [category], "high", 0.995, "block", reason, "codex_first_pass_batch10")
    print({"total": len(all_ids), "normal": len(NORMAL_IDS), "hold": len(HOLDS), "block": len(BLOCKS), "backup": str(BACKUP)})


if __name__ == "__main__":
    main()
