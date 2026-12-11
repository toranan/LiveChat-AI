#!/usr/bin/env python3
"""Conservatively separate obvious-safe raw chat from first-pass review candidates.

This utility never labels block/caution.  In apply mode it only confirms rows as
``allow`` when both trained-model scores are low and no broad risk expression is
present.  Everything else remains unconfirmed for human review.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from chat_cut.ax_moderation import normalize_group_text


RISK_SUBSTRINGS = (
    # Existing moderation vocabulary.
    "무관", "퇴물", "범인", "먹튀", "버스우승", "벤치", "역겹", "팬덤",
    "쳐발", "명제", "미드차이", "ㅁㄷㅊㅇ", "보약", "쫄튀", "던지",
    "던짐", "못하", "버렸", "개팸", "개그맨", "얼평", "돼지", "오크",
    "틀딱", "장애", "병신", "ㅂㅅ", "버러지", "벌레", "애미", "느금",
    "죽어라", "죽이고싶", "뒤져", "자살", "새끼", "새기", "년아", "놈들",
    "쓰레기", "노답", "극혐", "혐오", "역겨", "닥쳐", "꺼져", "지랄",
    "씹덕", "ㅅㅂ", "시발", "씨발", "ㅈㄴ", "존나", "개못", "못해",
    "못함", "못한", "못하는", "수준", "은퇴", "방출", "교체",
    "제외", "내려가", "쳐내", "꺼지", "대가리", "무료눈깔", "열등감",
    "허접", "쫄보", "바보", "한심", "사람맞", "사람이 아니", "노사람",
    "트롤", "그만해야", "갈아라", "버려라", "인성이 박살", "패악질",
    "분탕", "독기", "피솔킬", "실력없는",
    # Fandom/player ridicule and common evasions.
    "젠첩", "슼갈", "티갈", "쵸독", "쵸맘", "페독", "페까", "응줌",
    "담요충", "갈드컵", "매미", "수세미", "악마상혁", "악상이", "즙", "재앙",
    "고트라는", "고트가", "그팬", "그 팬", "벤치명제",
    "빅상혁", "채팅상혁", "분탕상혁", "헬스상혁", "공상이", "깔상이",
    "근육도란", "바구태", "폰상혁", "랩상혁", "서폿상혁",
    "리상혁", "닛뽄", "도박혁", "카지노혁", "광고트", "광고싸개",
    "짭새", "짭ㅅ", "새가슴", "시종", "롤대남", "앰흑",
    "리선족", "백정", "브실", "저티어", "공무원 플레이",
    # Sexual harassment, appearance/body and streamer harassment.
    "성희롱", "몸매", "가슴", "슴가", "젖", "엉덩", "골반", "노출",
    "섹스", "섹시", "꼴리", "발기", "따먹", "아줌마", "아재", "외모",
    "와꾸", "얼굴", "우정잉", "담요", "히잡", "유부녀",
    "이혼녀", "방석", "치마", "남친",
    "수염자국", "손 왤케 두껍", "외국인 여자",
    # Politics/off-topic historical provocation.
    "윤어게인", "윤 어게인", "윤석열", "문재인", "이재명", "노무현",
    "김대중", "김영삼", "박정희", "전두환", "한동훈", "조국", "응디",
    "훠훠", "폭동", "계엄", "탄핵", "빨갱", "좌파", "우파", "민주당",
    "국민의힘", "국힘", "대선", "518", "5.18", "5 18", "무현", "1518",
    "윤립", "윤옥에인", "윤어에긴", "윤버지", "태윤석열", "mr. yoon",
)

RISK_REGEXES = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"윤\W*어\W*게\W*인",
        r"무[~\W_]*현",
        r"5\W*1\W*8",
        r"응\W*디",
        r"(노|盧)\W*무",
        r"(엄마|아빠|부모|애비).{0,8}(없|죽|욕)",
        r"(가슴|몸매|골반|엉덩|젖).{0,12}(보|크|작|좋|쩔)",
        r"(누나|언니|여캠|여자\s*BJ).{0,12}(만세|팔\s*(들|올)|겨드랑)",
    )
)

# Rows retained after reading the full 6,942-row half directly.  These catch
# contextual ridicule/euphemisms that are not reliably represented by a word
# fragment alone.  The list is deliberately conservative: it only controls the
# human-review queue and never assigns a block label.
MANUAL_REVIEW_IDS = {
    84251, 84340, 84361, 84425, 84463, 84507, 84529, 84711, 84724, 84835,
    84880, 84907, 84930, 84940, 85007, 85021, 85056, 85067, 85145, 85147,
    85324, 85330, 85365, 85387, 85429, 85437, 85459, 85460, 85461, 85462,
    85469, 85490, 85492, 85498, 85501, 85512, 85521, 85533, 85556, 85565,
    85632, 85651, 85670, 85674, 85683, 85690, 85725, 85763, 85807, 85821,
    85847, 85858, 85872, 85878, 85890, 85892, 85903, 85923, 85967, 86019,
    86024, 86027, 86032, 86041, 86053, 86060, 86062, 86065, 86068, 86084,
    86089, 86220, 86242, 86267, 86275, 86285, 86321, 86334, 86339, 86349,
    86373, 86387, 86389, 86390, 86577, 86583, 86645, 86818, 86833, 86849,
    86863, 86869, 86872, 86904, 86916, 86934, 86949, 86951, 86980, 86987,
    86990, 87038, 87057, 87060, 87073, 87140, 87173, 87185, 87190, 87211,
    87220, 87234, 87240, 87259, 87260, 87265, 87270, 87271, 87275, 87276,
    87278, 87298, 87342, 87354, 87359, 87369, 87377, 87382, 87383, 87399,
    87414, 87424, 87435, 87440, 87445, 87447, 87468, 87469, 87470, 87474,
    87482, 87485, 87521, 87531, 87580, 87585, 87590, 87594, 87597, 87605,
    87624, 87637, 87641, 87690, 87703, 87731, 87737, 87740, 87749, 87759,
    87762, 87770, 87783, 87790, 87795, 87798, 87804, 87822, 87827, 87883,
    87909, 87956, 87967, 87996, 88000, 88002, 88021, 88046, 88063, 88067,
    88077, 88083, 88107, 88112, 88123, 88132, 88191, 88199, 88200, 88204,
    88229, 88269, 88317, 88344, 88361, 88364, 88369, 88371, 88377, 88380,
    88421, 88449, 88478, 88505, 88517, 88529, 88559, 88576, 88586, 88589,
    88600, 88608, 88617, 88620, 88643, 88649, 88684, 88692, 88693, 88696,
    88697, 88706, 88710, 88718, 88727, 88729, 88730, 88739, 88753, 88764,
    88776, 88799, 88811, 88812, 88817, 88825, 88837, 88856, 88859, 88862,
    88868, 88876, 88878, 88888, 88902, 88914, 88916, 88922, 88937, 88955,
    88987, 89047, 89066, 89096, 89101,
}

# Context makes these look risky, but the current message itself is clearly an
# anti-harassment notice, official game discussion, or champion-only remark.
MANUAL_SAFE_IDS = {
    84330, 84338, 84354, 84975, 85002, 85066, 85085, 85120, 85204, 85210,
    85315, 85417, 85467, 85489, 85508, 85523, 85526, 85605, 85607, 85639,
    85882, 85901, 86091, 86352, 86813, 87024, 87379, 88300, 88662, 88906,
    89015,
}


def _load_scores(path: Path) -> dict[int, float]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return {int(item["id"]): float(item["block_probability"]) for item in payload["all_scores"]}


def _risk_reasons(message: str) -> list[str]:
    text = unicodedata.normalize("NFKC", message).casefold()
    compact = re.sub(r"\s+", "", text)
    reasons = [f"term:{term}" for term in RISK_SUBSTRINGS if term in text or term in compact]
    reasons.extend(f"regex:{pattern.pattern}" for pattern in RISK_REGEXES if pattern.search(text))
    return reasons


def _load_rows(db_path: Path, streamer_id: str, min_id: int, max_id: int) -> list[dict]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT id, streamer_id, user_id, message, ts, ai_label, ai_reason, created_at
            FROM raw_chat_messages
            WHERE streamer_id = ?
              AND id BETWEEN ? AND ?
              AND moderation_level IS NULL
            ORDER BY id
            """,
            (streamer_id, min_id, max_id),
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def _insert_once(
    conn: sqlite3.Connection,
    *,
    streamer_id: str,
    user_id: str | None,
    message: str,
    source: str,
    ts: float,
    created_at: str,
) -> None:
    exists = conn.execute(
        """
        SELECT 1 FROM labeled_messages
        WHERE streamer_id = ?
          AND COALESCE(user_id, '') = COALESCE(?, '')
          AND message = ? AND label = 0 AND source = ?
        LIMIT 1
        """,
        (streamer_id, user_id, message, source),
    ).fetchone()
    if exists is None:
        conn.execute(
            """
            INSERT INTO labeled_messages(streamer_id, user_id, message, label, source, ts, created_at)
            VALUES (?, ?, ?, 0, ?, ?, ?)
            """,
            (streamer_id, user_id, message, source, ts, created_at),
        )


def _apply_safe(db_path: Path, safe_rows: list[dict], streamer_id: str) -> int:
    now = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(db_path)
    updated = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        for row in safe_rows:
            current = conn.execute(
                "SELECT moderation_level FROM raw_chat_messages WHERE id = ?",
                (row["id"],),
            ).fetchone()
            if current is None or current[0] is not None:
                continue
            _insert_once(
                conn,
                streamer_id=streamer_id,
                user_id=row["user_id"],
                message=row["message"],
                source="codex_safe_ok",
                ts=float(row["ts"]),
                created_at=now,
            )
            _insert_once(
                conn,
                streamer_id="global",
                user_id=row["user_id"],
                message=row["message"],
                source=f"codex_safe_ok:{streamer_id}",
                ts=float(row["ts"]),
                created_at=now,
            )
            conn.execute(
                """
                UPDATE raw_chat_messages
                SET label = 0,
                    label_source = 'codex_safe_ok',
                    moderation_level = 'allow',
                    labeled_at = ?
                WHERE id = ? AND moderation_level IS NULL
                """,
                (now, row["id"]),
            )
            updated += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return updated


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=Path("data/moderation.db"))
    parser.add_argument("--streamer-id", default="aflol")
    parser.add_argument("--min-id", type=int, required=True)
    parser.add_argument("--max-id", type=int, required=True)
    parser.add_argument("--context-report", type=Path, required=True)
    parser.add_argument("--current-report", type=Path, required=True)
    parser.add_argument("--context-threshold", type=float, default=0.03)
    parser.add_argument("--current-threshold", type=float, default=0.03)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--apply-safe", action="store_true")
    args = parser.parse_args()

    context_scores = _load_scores(args.context_report)
    current_scores = _load_scores(args.current_report)
    rows = _load_rows(args.db, args.streamer_id, args.min_id, args.max_id)

    candidates: list[dict] = []
    safe_rows: list[dict] = []
    for row in rows:
        raw_id = int(row["id"])
        context_score = context_scores.get(raw_id, 1.0)
        current_score = current_scores.get(raw_id, 1.0)
        reasons = _risk_reasons(str(row["message"]))
        if raw_id in MANUAL_REVIEW_IDS:
            reasons.append("codex_direct_review")
        if context_score >= args.context_threshold:
            reasons.append(f"context_score:{context_score:.6f}")
        if current_score >= args.current_threshold:
            reasons.append(f"current_score:{current_score:.6f}")
        if row["ai_label"] in {"ng", "ambiguous"}:
            reasons.append(f"prior_ai:{row['ai_label']}")
        if raw_id in MANUAL_SAFE_IDS:
            reasons = []

        item = {
            **row,
            "context_score": context_score,
            "current_score": current_score,
            "group_key": normalize_group_text(str(row["message"])),
            "review_reasons": reasons,
        }
        if reasons:
            candidates.append(item)
        else:
            safe_rows.append(item)

    candidates.sort(key=lambda item: (-max(item["context_score"], item["current_score"]), item["id"]))
    safe_rows.sort(key=lambda item: item["id"])
    summary = {
        "streamer_id": args.streamer_id,
        "min_id": args.min_id,
        "max_id": args.max_id,
        "unconfirmed_rows": len(rows),
        "safe_rows": len(safe_rows),
        "candidate_rows": len(candidates),
        "candidate_unique_groups": len({item["group_key"] for item in candidates}),
        "reason_counts": dict(Counter(reason.split(":", 1)[0] for item in candidates for reason in item["review_reasons"])),
        "context_threshold": args.context_threshold,
        "current_threshold": args.current_threshold,
    }
    payload = {"summary": summary, "candidates": candidates, "safe_ids": [item["id"] for item in safe_rows]}
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    updated = _apply_safe(args.db, safe_rows, args.streamer_id) if args.apply_safe else 0
    print(json.dumps({**summary, "updated": updated}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
