#!/usr/bin/env python3
"""Apply a diverse first-pass review using the confirmed moderation policy."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from chat_cut.moderation_db import get_raw_chat_message, upsert_raw_chat_review
from chat_cut.mod_webapp import _set_raw_moderation_level


ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"
BACKUP = ROOT / "data" / "moderation.before_first_pass_batch08_20260912.db"

# Game-state reactions, neutral context, praise, and permissible player/team
# performance assessments.  They are intentionally reviewed rather than
# propagated as a general allow rule.
NORMAL_IDS = {
    24745, 36477, 106044, 145122, 170344, 172724, 178515, 213989, 214167,
    228949, 243818, 250688, 257819,
    24480, 102824, 133890, 151617, 181174, 197404, 197811, 200834, 200953,
    201324, 250483,
    28557, 28643, 57405, 96740, 130980, 135316, 138607, 147727, 195812,
    204463, 214650, 228280, 234734,
    229689, 46283, 168106, 187426, 192718,
    19436, 22296, 105674, 139037, 172375, 194850,
}

# Specific in-game death/play mockery is caution rather than a personal threat.
CAUTIONS = {
    41903: ("gameplay_sarcasm", "스매쉬의 게임 내 사망 장면을 거칠게 비꼰 표현"),
}

# These remain a reusable boundary-case queue; no block/allow learning should
# be inferred from them until the user sets the edge policy.
HOLDS = {
    231957: ("legal_threat_context_unresolved", "고소한다는 표현이 방송 농담인지 실제 이용자 위협인지 불명확"),
    247127: ("reporting_context_unresolved", "신고 의사가 게임 내 신고인지 이용자 공격인지 불명확"),
    203098: ("violent_statement_unresolved", "폭력 묘사가 있으나 특정 대상 위협인지 맥락이 불명확"),
    186520: ("age_gender_context_unresolved", "아줌마들이 지칭하는 대상과 비하 의도가 불명확"),
    228850: ("age_gender_context_unresolved", "아줌마의 지칭 대상이 불명확"),
    102238: ("identity_generalization", "성적 지향과 성별을 일반화한 표현의 제재 경계 사례"),
    60753: ("identity_slang_unresolved", "게이템이 성적 지향 비하인지 게임 은어인지 경계 사례"),
    64297: ("identity_slang_unresolved", "게이플레이가 성적 지향 비하인지 게임 은어인지 경계 사례"),
    103590: ("target_unresolved", "빅버러지의 지칭 대상이 선수·이용자·게임 대상 중 불명확"),
    169291: ("nickname_unresolved", "게이티의 대상과 용례가 불명확"),
    173034: ("identity_target_unresolved", "게이들이 지칭하는 대상 및 비하 강도가 불명확"),
    234418: ("target_unresolved", "빅버러지의 지칭 대상이 불명확"),
    280026: ("nickname_unresolved", "구버러지의 대상과 비하 여부가 불명확"),
    65545: ("fandom_taunt_boundary", "팬을 향한 가벼운 도발과 팬덤 비하의 경계 사례"),
}

BLOCKS = {
    129297: ("political_meme", "운지를 정치 밈으로 사용"),
    196772: ("political_meme", "찢 정치 밈 사용"),
    196798: ("political_meme", "찢 정치 밈 사용"),
    196894: ("political_disparagement", "정치인 별칭을 결합해 조롱"),
    260998: ("political_content", "실제 정치인과 정부를 언급해 비교"),
    31288: ("age_gender_disparagement", "여성을 아줌마들로 묶어 비하"),
    52022: ("gender_stereotype_disparagement", "페이커를 여경으로 조롱"),
    59829: ("gender_stereotype_disparagement", "여경 고정관념으로 미드 플레이어를 조롱"),
    99002: ("appearance_disparagement", "상대에게 굶으라며 돼지라고 외모 비하"),
    148413: ("gender_stereotype_disparagement", "페이커 별칭에 여경을 결합해 조롱"),
    195150: ("gender_stereotype_disparagement", "캐릭터/플레이어를 여경으로 조롱"),
    196183: ("gender_stereotype_disparagement", "캐릭터를 여경으로 지칭해 조롱"),
    202513: ("team_gender_disparagement", "티원을 여성·나이대 목소리로 흉내 내며 조롱"),
    204938: ("gender_stereotype_disparagement", "캐릭터/플레이어를 여경으로 조롱"),
    64541: ("chat_user_disparagement", "다른 이용자 집단을 버러지들이라 부르며 배척"),
    198223: ("identity_slur_personal_attack", "UI 담당자를 성적 지향 비하어로 직접 공격"),
    254139: ("chat_user_disparagement", "이용자 집단을 틀딱들이라고 비하"),
    29603: ("fandom_disparagement", "젠지 팬들을 억까 집단으로 공격"),
    60739: ("fandom_disparagement", "티원 팬 전체의 열등감을 단정해 비하"),
    63645: ("fandom_disparagement", "젠지 팬들을 조롱"),
    66080: ("fandom_disparagement", "젠지 팬을 멸칭으로 부르고 집단 비하"),
    175728: ("fandom_disparagement", "티원 팬 멸칭을 사용"),
    193721: ("fandom_disparagement", "젠지 팬을 멸칭으로 부르며 음흉한 집단으로 공격"),
    203179: ("fandom_disparagement", "젠지 팬을 멸칭으로 부르며 집단 비하"),
    211379: ("fandom_disparagement", "티원 팬 전체를 더럽다고 비하"),
    222281: ("fandom_disparagement", "특정 팬덤 전체를 조롱"),
    227733: ("fandom_disparagement", "젠지 팬 멸칭을 사용하고 음해 집단으로 지목"),
    248455: ("fandom_disparagement", "젠지 팬들을 조롱"),
    180520: ("player_comparison_disparagement", "구마와 쵸비를 누가 더 못하는지 비교해 낮춤"),
    188969: ("player_comparison_disparagement", "구마와 쵸비를 못하는 쪽으로 비교해 낮춤"),
    199209: ("career_player_disparagement", "구마의 원딜 자격 자체를 부정하며 공격"),
    227132: ("player_derogatory_label", "시우를 범인으로 직접 지목"),
    233478: ("direct_player_disparagement", "페이커에게 강한 욕설을 붙여 직접 비하"),
}


def main() -> None:
    all_ids = set(NORMAL_IDS) | set(CAUTIONS) | set(HOLDS) | set(BLOCKS)
    assert len(all_ids) == len(NORMAL_IDS) + len(CAUTIONS) + len(HOLDS) + len(BLOCKS)

    with sqlite3.connect(DB, timeout=30) as conn:
        existing = {
            int(row[0])
            for row in conn.execute(
                "SELECT raw_id FROM raw_chat_reviews WHERE raw_id IN (%s)"
                % ",".join("?" for _ in all_ids),
                tuple(sorted(all_ids)),
            )
        }
    if existing:
        raise RuntimeError(f"sample contains already reviewed rows: {sorted(existing)}")

    if BACKUP.exists():
        BACKUP.unlink()
    with sqlite3.connect(DB, timeout=30) as source, sqlite3.connect(BACKUP) as target:
        source.backup(target)

    for raw_id in sorted(NORMAL_IDS):
        upsert_raw_chat_review(
            DB, raw_id, ["first_pass_normal"], "none", 0.96, "normal",
            "1차 검수: 게임 맥락·정보·응원 또는 허용된 선수/팀 경기력 평가",
            "codex_first_pass_batch08",
        )

    for raw_id, (category, reason) in sorted(CAUTIONS.items()):
        upsert_raw_chat_review(DB, raw_id, [category], "low", 0.88, "caution", reason, "codex_first_pass_batch08")

    for raw_id, (subcategory, reason) in sorted(HOLDS.items()):
        upsert_raw_chat_review(
            DB, raw_id, ["ambiguous_training_candidate", subcategory], "low", 0.5,
            "hold", reason, "codex_first_pass_batch08",
        )

    for raw_id, (category, reason) in sorted(BLOCKS.items()):
        raw = get_raw_chat_message(DB, raw_id)
        if raw is None:
            raise RuntimeError(f"raw row missing: {raw_id}")
        _set_raw_moderation_level(raw, "block")
        upsert_raw_chat_review(DB, raw_id, [category], "high", 0.995, "block", reason, "codex_first_pass_batch08")

    print({"total": len(all_ids), "normal": len(NORMAL_IDS), "caution": len(CAUTIONS), "hold": len(HOLDS), "block": len(BLOCKS), "backup": str(BACKUP)})


if __name__ == "__main__":
    main()
