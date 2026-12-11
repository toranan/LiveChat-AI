#!/usr/bin/env python3
"""Confirm today's SOOP operator kicks/mutes as block reviews."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"
BACKUP = ROOT / "data" / "moderation.before_operator_enforcement_policy_20260913.db"
START_UTC = "2026-09-12T15:00:00+00:00"

DETAILS = {
    337793: (["operator_enforcement", "fandom_generalization", "fandom_provocation"], "타팀 팬을 열등감 있는 집단으로 일반화한 팬덤 비하"),
    337854: (["operator_enforcement", "operator_context", "chat_policing"], "표면상 정화 요구이나 실제 운영자가 분탕·도배 문맥으로 강퇴한 채팅"),
    337949: (["operator_enforcement", "operator_context", "cross_broadcast_meme"], "표면상 칭찬이나 실제 운영자가 방송 문맥에 따라 강퇴한 채팅"),
    338108: (["operator_enforcement", "player_disparagement", "derogatory_nickname", "title_ridicule"], "선수 멸칭과 무관 조롱을 결합한 선수 비하"),
    338967: (["operator_enforcement", "fandom_generalization", "fandom_provocation"], "타팀 팬을 열등감 있는 집단으로 일반화한 팬덤 비하"),
    339096: (["operator_enforcement", "direct_personal_insult"], "상대 이용자에게 찐따라고 한 직접 인신공격"),
    340183: (["operator_enforcement", "player_harassment", "title_ridicule", "elimination_taunt"], "무관 프레임과 처형 표현을 사용한 선수 괴롭힘"),
    340245: (["operator_enforcement", "player_harassment", "elimination_taunt"], "선수를 처형 대상으로 표현한 선수 괴롭힘"),
    343924: (["operator_enforcement", "player_betrayal_harassment"], "선수를 배신자로 규정한 선수 괴롭힘"),
    343995: (["operator_enforcement", "player_betrayal_harassment"], "제우스·구마유시를 배신자로 규정한 선수 비하"),
    345153: (["operator_enforcement", "player_betrayal_harassment"], "선수들을 배신즈로 낮춰 부른 집단 비하"),
    345609: (["operator_enforcement", "player_betrayal_harassment", "elimination_taunt"], "배신자 프레임에 처단 요구를 결합한 선수 괴롭힘"),
    346123: (["operator_enforcement", "viewer_group_insult", "self_harm_encouragement"], "의견이 다른 시청자 집단을 낮추고 자해를 권유한 표현"),
    346296: (["operator_enforcement", "player_disparagement", "derogatory_nickname", "carried_ridicule"], "선수 멸칭과 버스·캐리 조롱을 결합한 선수 비하"),
    346007: (["operator_enforcement", "operator_context"], "표면상 경기 발언이나 실제 운영자가 반복·분탕 문맥으로 채금한 채팅"),
    347435: (["operator_enforcement", "gender_derogation", "direct_profanity"], "성별 고정관념 표현과 직접 욕설을 결합한 비하"),
    347684: (["operator_enforcement", "gender_age_harassment", "targeted_expulsion"], "여성을 아줌마로 낮춰 부르고 퇴장을 요구한 비하"),
    347688: (["operator_enforcement", "marital_status_harassment", "sexual_objectification", "targeted_expulsion"], "혼인 상태로 여성을 대상화하고 퇴장을 요구한 괴롭힘"),
    347727: (["operator_enforcement", "operator_context", "obfuscated_expression_unresolved"], "축약·띄어쓰기 표현의 의미는 불명확하지만 실제 운영자가 강퇴한 채팅"),
    347578: (["operator_enforcement", "operator_context", "obfuscated_expression_unresolved"], "초성 표현의 의미는 불명확하지만 실제 운영자가 강퇴한 채팅"),
    349564: (["operator_enforcement", "other_broadcaster_harassment", "cross_channel_callout", "direct_personal_insult"], "타 방송인을 끌고 와 어그로·수준으로 공격한 채널 간 분탕"),
    349759: (["operator_enforcement", "sexual_harassment_pose_request", "announcer_harassment"], "화면에 나온 아나운서에게 신체 노출을 유도하는 만세 자세를 요구한 성희롱"),
    350133: (["operator_enforcement", "player_disparagement", "derogatory_nickname", "carried_ridicule"], "선수 멸칭과 버스 조롱을 결합한 선수 비하"),
    350288: (["operator_enforcement", "fandom_slur", "fandom_generalization"], "분탕을 말리는 형식 안에서 팬덤 멸칭으로 집단을 공격한 비하"),
    350372: (["operator_enforcement", "team_disparagement", "direct_profanity"], "팀의 가치를 팬 수 외에는 아무것도 없다고 깎아내린 팀 비하"),
    350426: (["operator_enforcement", "team_disparagement", "loss_ridicule"], "패배와 월즈 진출 결과를 이용해 팀 전체를 조롱한 표현"),
    352990: (["operator_enforcement", "broadcast_metrics_provocation"], "공식방 시청자 수를 낮춰 말하며 반응을 유도해 운영자가 강퇴한 방송 분탕"),
    353022: (["operator_enforcement", "fandom_mockery"], "특정 팀 팬 전체가 부들거린다고 조롱한 팬덤 비하"),
    353770: (["operator_enforcement", "player_direct_insult", "champion_skill_ridicule"], "선수를 그새끼로 지칭하며 챔피언 실력을 절대 못한다고 공격한 선수 비하"),
}


def main() -> None:
    if BACKUP.exists():
        raise FileExistsError(f"backup already exists: {BACKUP}")

    with sqlite3.connect(DB, timeout=30) as source, sqlite3.connect(BACKUP) as target:
        source.backup(target)

    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(DB, timeout=30) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT DISTINCT r.id, r.message
            FROM labeled_messages AS l
            JOIN raw_chat_messages AS r
              ON r.streamer_id = l.streamer_id
             AND r.user_id = l.user_id
             AND r.ts = l.ts
            WHERE l.streamer_id = 'aflol'
              AND l.source IN ('kick', 'mute')
              AND l.created_at >= ?
            ORDER BY r.id
            """,
            (START_UTC,),
        ).fetchall()
        if len(rows) != len(DETAILS):
            raise RuntimeError(f"expected 29 linked rows, found {len(rows)}")
        if {int(row["id"]) for row in rows} != set(DETAILS):
            raise RuntimeError("linked operator rows do not match the reviewed policy set")

        for row in rows:
            raw_id = int(row["id"])
            categories, reason = DETAILS[raw_id]

            conn.execute(
                """
                UPDATE raw_chat_messages
                SET label = 1,
                    label_source = 'operator_enforcement_policy_20260913',
                    moderation_level = 'block',
                    labeled_at = ?
                WHERE id = ?
                """,
                (now, raw_id),
            )
            conn.execute(
                """
                INSERT INTO raw_chat_reviews(
                    raw_id, categories, severity, confidence, decision,
                    reason, reviewer, reviewed_at
                )
                VALUES(?, ?, 'high', 1.0, 'block', ?,
                       'operator_enforcement_policy_20260913', ?)
                ON CONFLICT(raw_id) DO UPDATE SET
                    categories = excluded.categories,
                    severity = excluded.severity,
                    confidence = excluded.confidence,
                    decision = excluded.decision,
                    reason = excluded.reason,
                    reviewer = excluded.reviewer,
                    reviewed_at = excluded.reviewed_at
                """,
                (raw_id, json.dumps(categories, ensure_ascii=False), reason, now),
            )
        conn.commit()

    print(f"confirmed block reviews: {len(rows)}")
    print(f"backup: {BACKUP}")


if __name__ == "__main__":
    main()
