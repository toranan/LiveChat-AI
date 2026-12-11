#!/usr/bin/env python3
"""Correct bulk-safe rows exposed by the hostile-language policy refinement."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from chat_cut.moderation_db import get_raw_chat_message, upsert_raw_chat_review
from chat_cut.mod_webapp import _set_raw_moderation_level

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"
STREAMER_ID = "aflol"

NORMAL_IDS = {69944, 133107, 136292, 158237, 236360, 269528}

HOLDS = {
    23320: "진짜 ㅈ같이 못한다의 대상이 생략되어 선수·팀·플레이를 구분할 수 없음",
    38714: "향러마냥의 지칭 대상과 조롱 대상이 불명확",
    120459: "매너가 ㅈ같다는 구체적 대상이 불명확",
    169751: "ㅈ같네의 대상이 생략됨",
    172082: "ㅈ같이 못해졌냐의 대상이 생략됨",
    184690: "ㅈ같다의 대상이 생략됨",
    248632: "ㅈ같이 못하네의 대상이 생략됨",
    263810: "ㅈ같이 못하네의 대상이 생략됨",
    275275: "ㅈ같다진짜의 대상이 생략됨",
    279515: "표현의 대상과 131의 의미가 불명확",
}

BLOCKS = {
    123499: ("team_disparagement", "젠지의 칼리스타 픽을 ㅈ같다고 적대적으로 공격"),
    123535: ("team_disparagement", "젠지의 칼리스타 픽을 ㅈ같다고 적대적으로 공격"),
    156845: ("team_disparagement", "딮기가 롤드컵에 가지 말라며 ㅈ같이 못한다고 공격"),
    168717: ("direct_player_disparagement", "시우에게 ㅈㄴ 못한다고 직접 공격"),
    172742: ("team_disparagement", "딮기 조합을 ㅈ같다고 적대적으로 공격"),
    212403: ("direct_player_disparagement", "페이즈에게 ㅈㄴ 못한다고 직접 공격"),
    218673: ("direct_player_disparagement", "시우에게 ㅈㄴ 못한다고 직접 공격"),
    245238: ("direct_player_disparagement", "쇼메에게 ㅈㄴ 못한다고 직접 공격"),
    276805: ("direct_player_disparagement", "페이즈에게 ㅈㄴ 못한다고 직접 공격"),
    287511: ("hostile_gameplay_disparagement", "미드 역할을 ㅈ같이 못한다고 적대적으로 공격"),
    288224: ("hostile_gameplay_disparagement", "선수의 텔 판단을 아마추어보다 못하다고 낮추고 팀을 욕설로 공격"),
}


def clear_bulk_safe_label(conn: sqlite3.Connection, raw: dict) -> None:
    sources = ("manual_ok", "manual_ng", "codex_safe_ok")
    global_sources = tuple(f"{source}:{raw['streamer_id']}" for source in sources)
    conn.execute(
        """
        DELETE FROM labeled_messages
        WHERE streamer_id = ? AND COALESCE(user_id, '') = COALESCE(?, '')
          AND message = ? AND source IN (?, ?, ?)
        """,
        (raw["streamer_id"], raw["user_id"], raw["message"], *sources),
    )
    conn.execute(
        """
        DELETE FROM labeled_messages
        WHERE streamer_id = 'global' AND COALESCE(user_id, '') = COALESCE(?, '')
          AND message = ? AND source IN (?, ?, ?)
        """,
        (raw["user_id"], raw["message"], *global_sources),
    )
    conn.execute(
        """
        UPDATE raw_chat_messages
        SET label = NULL, label_source = NULL, moderation_level = NULL, labeled_at = NULL
        WHERE id = ?
        """,
        (raw["id"],),
    )


def main() -> None:
    for raw_id in sorted(NORMAL_IDS):
        upsert_raw_chat_review(DB, raw_id, ["non_disparaging_context"], "none", 1.0, "normal", "문맥 검수: 게임 대상·불만 표현 또는 선수에 대한 동정/칭찬", "bulk_safe_hostile_repair")

    with sqlite3.connect(DB, timeout=60) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        try:
            for raw_id, reason in HOLDS.items():
                raw = conn.execute("SELECT * FROM raw_chat_messages WHERE id = ?", (raw_id,)).fetchone()
                if raw is None:
                    raise RuntimeError(f"raw row missing: {raw_id}")
                clear_bulk_safe_label(conn, dict(raw))
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    for raw_id, reason in HOLDS.items():
        upsert_raw_chat_review(DB, raw_id, ["ambiguous_training_candidate", "hostile_target_unresolved"], "low", 0.5, "hold", reason, "bulk_safe_hostile_repair")

    for raw_id, (category, reason) in BLOCKS.items():
        raw = get_raw_chat_message(DB, raw_id)
        if raw is None:
            raise RuntimeError(f"raw row missing: {raw_id}")
        _set_raw_moderation_level(raw, "block")
        upsert_raw_chat_review(DB, raw_id, [category], "high", 1.0, "block", reason, "bulk_safe_hostile_repair")

    print({"normal": len(NORMAL_IDS), "hold": len(HOLDS), "block": len(BLOCKS)})


if __name__ == "__main__":
    main()
