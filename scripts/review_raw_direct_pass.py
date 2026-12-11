#!/usr/bin/env python3
"""Direct, conservative first-pass labeling for a bounded raw-chat range.

This script deliberately does not read model scores or prior AI labels.  It only
confirms messages as ``allow`` when a direct content review found no reason to
send them to the caution/block queue.  Candidate rows remain unconfirmed and
are marked ``ambiguous`` so they are visible in the web review UI.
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
from review_raw_first_pass import RISK_REGEXES, RISK_SUBSTRINGS


# Expressions found while directly reading the 2026-08-27 second half.  These
# are queueing signals, not automatic block labels.
DIRECT_RISK_SUBSTRINGS = RISK_SUBSTRINGS + (
    "원딜차이", "원딜 차이", "ㅇㄷㅊㅇ", "서폿차이", "서폿 차이",
    "ㅅㅍㅊㅇ", "정글차이", "정글 차이", "ㅈㄱㅊㅇ", "탑차이",
    "탑 차이", "ㅌㅊㅇ", "힐싸개", "궁싸개", "라딸", "롤알못",
    "프로 맞", "프로맞", "프로가", "롤 접", "롤접", "브론즈냐",
    "폐급", "자격 미달", "자격미달", "사람아니", "인간아니",
    "인간임", "병x", "ㅄ", "ㅎㄴㅊ", "한남", "여경",
    "성범죄", "전자발찌", "키스", "못생", "마빡", "면상이",
    "살빼", "살 빼", "다이어트", "마운자로", "뚱뚱", "몸만사리",
    "몸만 사리", "잉태", "애기낳", "애긔낳", "뽀뽀", "오체분시",
    "부모 찾", "좀 씻", "끼린내", "싸댁이", "싸대기", "멍청",
    "뇌가", "병원 가", "비호감", "꼬라지", "통수친", "패작",
    "버스를 탄", "버스탔", "버스 탔", "구멍이", "줌마", "노괴",
    "롤틀딱", "듣보", "원숭이", "조카우트", "조까우트", "ㅈ가우트",
    "십카우트", "싶카우트", "스몰게임", "스몰 게임", "잠수혁",
    "설거지상혁", "폰상이", "공룡상혁", "유학상혁", "버거킹겐",
    "똥헨즈", "디아블잠보", "받아쓰기형", "도란급", "은태",
    "2군급", "한대맞", "맞아야지", "가서 자", "잠이나", "쳐자",
    "끄지라", "참교육", "정의구현", "군대가자", "입대하자",
    "윤again", "윤여게인", "윤어걱인", "윤어게임", "ㅇㅇㄱㅇ",
    # Additional signals found while reading the 2026-08-28/30 collection.
    # These only keep a row in the human-review queue; they never auto-block.
    "기부온", "쵸머", "사형", "능욕", "오열", "굿바이", "빵셔틀", "ㅈ같", "좆같",
    "찐따", "이렐충", "다신 보지", "버스만타", "닦이", "대석열",
    "윤맘", "씹", "ㅗㅜㅑ", "ㅓㅜㅑ", "어흐", "친일",
    "기도원", "로머상혁", "윧맘", "친북", "기생수", "짐승",
    "정신병", "정병", "지능충", "나가뒤", "뒤지", "쳐맞", "처맞",
    "더이상보지", "더 이상 보지", "다신", "똥머", "개털", "개빡",
    "멸망", "맛집", "잘가", "범부", "빈집", "떡락", "탈모",
    "겨드랑", "허벅지", "변태",
    "김건희", "기도메타", "가이드온", "고막상혁", "곰가상혁",
    "분데상혁", "뭐하냐", "뭐하노", "뭐하는", "뭐하러", "왜저러",
    "왜 저러", "답답", "정신차", "잘하는게 뭐", "하는게 뭐",
    "아무것도 안", "아무것도안", "무쓸모", "한계", "최악", "원툴",
    "개판", "뇌절", "쪽팔", "나락", "개발리", "개발렸", "던져",
    "던졌", "바텀차이", "바텀 차이", "그탑", "1인분", "에이밍 나가",
    "로머는 걍 나가", "로명보 나가", "똥대똥", "개똥", "미드똥",
    "똥플러스", "대똥딮", "대 똥 딮", "털리",
)

# The streamer explicitly treats this light meme by itself as acceptable.
# Other political/offensive terms in the same message still create reasons.
DIRECT_ALLOWED_SUBSTRINGS = {"훠훠"}

# A bare gameplay assessment is permitted: e.g. "타워를 치질 못해",
# "루시안도 존나 세다", or "티원 수성이 존나 좋다".  These fragments
# stay in the queue only when they combine with a player-directed strong insult.
CONTEXT_FREE_GAMEPLAY_TERMS = {"못하", "못해", "못함", "못한", "못하는", "존나", "ㅈㄴ"}
PLAYER_NAMES = (
    "페이커", "상혁", "도란", "쵸비", "오너", "구마", "케리아", "룰러",
    "제카", "캐니언", "쇼메", "스매쉬", "딜라이트", "페이즈", "바이퍼",
    "루시드", "시우", "제우스", "에이밍", "태윤",
)
PLAYER_PERFORMANCE_TERMS = ("못하", "못해", "못함", "못한", "못하는", "최악", "노답", "폐급")
STRONG_PROFANITY_TERMS = ("존나", "ㅈㄴ", "씨발", "시발", "ㅅㅂ", "좆", "ㅈ같", "씹최악")

DIRECT_RISK_REGEXES = RISK_REGEXES + (
    # Do not confuse the identity term with the extremely frequent word 게임.
    re.compile(r"게이(?![ㅁ밍무])", re.IGNORECASE),
    re.compile(r"윤\W*(?:여|어)\W*(?:게|걱)\W*(?:인|임)", re.IGNORECASE),
    re.compile(r"(?:죽|뒤)\W*(?:인|여|였|엿|졌|졋|었|엇|으면)", re.IGNORECASE),
    re.compile(r"(?:원\s*딜|서\s*폿|정\s*글|미\s*드|탑)\W*차\W*이", re.IGNORECASE),
    re.compile(r"빅\W*상\W*혁", re.IGNORECASE),
    re.compile(r"병\W*시", re.IGNORECASE),
    re.compile(r"저런.{0,20}솔킬", re.IGNORECASE),
    re.compile(r"솔킬.{0,20}(?:따이|당하|몇\W*번)", re.IGNORECASE),
)


def _normalize_match_value(value: str) -> tuple[str, str]:
    text = unicodedata.normalize("NFKC", value).casefold()
    return text, re.sub(r"\s+", "", text)


NORMALIZED_DIRECT_RISK_SUBSTRINGS = tuple(
    (term, *_normalize_match_value(term))
    for term in DIRECT_RISK_SUBSTRINGS
    if term not in DIRECT_ALLOWED_SUBSTRINGS | CONTEXT_FREE_GAMEPLAY_TERMS
)


# Contextual ridicule/euphemisms which would not be found reliably by a short
# word fragment.  Every row below was selected while reading the raw messages
# in ID order; the IDs only retain rows for the user's final review.
MANUAL_REVIEW_IDS = {
    89116, 89145, 89152, 89157, 89170, 89210, 89211, 89223, 89234, 89281,
    89357, 89360, 89367, 89412, 89413, 89444, 89448, 89452, 89462, 89476,
    89490, 89501, 89503, 89517, 89542, 89559, 89575, 89584, 89586, 89587,
    89591, 89595, 89597, 89598, 89604, 89611, 89612, 89614, 89643, 89652,
    89662, 89668, 89684, 89716, 89747, 89748, 89750, 89751, 89764, 89772,
    89790, 89807, 89824, 89871, 89928, 89931, 89938, 89962, 89965, 90045,
    90102, 90104, 90127, 90134, 90145, 90153, 90177, 90223, 90225, 90234,
    90246, 90249, 90315, 90323, 90325, 90331, 90337, 90340, 90363, 90388,
    90389, 90392, 90401, 90412, 90421, 90424, 90429, 90434, 90448, 90451,
    90456, 90457, 90469, 90472, 90490, 90495, 90523, 90537, 90545, 90555,
    90606, 90608, 90624, 90633, 90647, 90654, 90656, 90784, 90786, 90832,
    90861, 90864, 90878, 90896, 90897, 90898, 90923, 90926, 90932, 90947,
    91016, 91017, 91043, 91052, 91083, 91087, 91095, 91117, 91167, 91259,
    91265, 91277, 91285, 91335, 91352, 91370, 91382, 91387, 91394, 91406,
    91410, 91417, 91426, 91465, 91482, 91485, 91542, 91548, 91552, 91577,
    91584, 91586, 91658, 91664, 91671, 91673, 91678, 91685, 91688, 91696,
    91714, 91723, 91727, 91735, 91740, 91758, 91849, 91852, 91866, 91874,
    91886, 91920, 91921, 91924, 91953, 91975, 91987, 91998, 92002, 92014,
    92016, 92029, 92044, 92048, 92059, 92066, 92082, 92089, 92093, 92115,
    92136, 92144, 92151, 92171, 92177, 92178, 92184, 92188, 92197, 92201,
    92207, 92222, 92224, 92226, 92236, 92238, 92239, 92242, 92248, 92260,
    92261, 92263, 92272, 92280, 92287, 92289, 92302, 92305, 92307, 92308,
    92313, 92314, 92317, 92326, 92329, 92331, 92339, 92346, 92355, 92357,
    92361, 92409, 92435, 92436, 92482, 92528, 92532, 92545, 92549, 92550,
    92589, 92603, 92629, 92640, 92660, 92679, 92687, 92702, 92711, 92716,
    92720, 92727, 92744, 92745, 92756, 92768, 92771, 92784, 92786, 92805,
    92825, 92829, 92847, 92854, 92869, 92886, 92896, 92899, 92908, 92914,
    92923, 92931, 92942, 92948, 92972, 92981, 92997, 93005, 93021, 93031,
    93067, 93105, 93124, 93148, 93171, 93172, 93176, 93180, 93186, 93192,
    93198, 93209, 93219, 93227, 93234, 93237, 93239, 93241, 93242, 93245,
    93252, 93253, 93259, 93266, 93269, 93270, 93280, 93288, 93291, 93297,
    93300, 93302, 93310, 93311, 93316, 93322, 93323, 93326, 93327, 93331,
    93343, 93346, 93354, 93357, 93362, 93426, 93467, 93474, 93481, 93519,
    93521, 93526, 93541, 93547, 93550, 93554, 93566, 93570, 93587, 93605,
    93612, 93631, 93635, 93662, 93672, 93673, 93692, 93694, 93705, 93711,
    93712, 93725, 93726, 93737, 93742, 93765, 93783, 93787, 93810, 93815,
    93820, 93830, 93845, 93848, 93854, 93856, 93870, 93879, 93880, 93904,
    93918, 93920, 94163, 94177, 94212, 94255, 94336, 94356, 94367, 94518,
    94648, 94664, 94755, 94758, 94765, 94766, 94769, 94781, 94782, 94810,
    94824, 94860, 94862, 94871, 94895, 94906, 94935, 94952, 94961, 94985,
    95007, 95041, 95055, 95084, 95085, 95096, 95112, 95158, 95196, 95203,
    95204, 95228, 95236, 95238, 95242, 95243, 95250, 95252, 95259, 95268,
    95272, 95278, 95281, 95298, 95314, 95320, 95328, 95389, 95397, 95405,
    95413, 95417, 95427, 95428, 95437, 95444, 95448, 95450, 95452, 95454,
    95460, 95461, 95465, 95468, 95471, 95475, 95478, 95482, 95509, 95513,
    95530, 95537, 95539, 95543, 95544, 95545, 95553, 95556, 95561, 95565,
    95585, 95598, 95615, 95617, 95643, 95655, 95671, 95678, 95679, 95692,
    95719, 95727, 95766, 95820, 95825, 95826, 95832, 95851, 95856, 95857,
    95912, 95921, 95935, 95936, 95940, 95941, 95954, 95964, 95999, 96010,
    96014, 96025,
    # Context-only candidates from the 2026-08-28/30 collection.
    110230, 111324, 111359, 111565, 116491, 116508, 116752, 116764,
    116791, 120686, 122713, 122782, 124613, 125811, 125944,
}


# Obvious-safe rows which contain a risky-looking fragment only because they
# discuss a song/champion, quote an anti-harassment action, or contain an
# unrelated word such as 컨트롤/안돼지.  These were also checked directly.
MANUAL_SAFE_IDS = {
    89292, 89588, 89620, 89623, 89657, 89879, 89988, 90150, 90199, 90251,
    90285, 90348, 90446, 90453, 90462, 90632, 90650, 90708, 90893, 90943,
    90957, 91035, 91134, 91246, 91273, 91314, 91328, 91401, 91649, 91666,
    92210, 92557, 93450, 93461, 93513, 93563, 93890, 94075, 94132, 94182,
    94266, 94950, 95240, 95450, 95476, 95508, 95620, 95705, 95726, 95903,
    95956, 96002, 96043, 96048,
}


def risk_reasons(message: str) -> list[str]:
    text, compact = _normalize_match_value(message)
    reasons = [
        f"term:{term}"
        for term, normalized_term, compact_term in NORMALIZED_DIRECT_RISK_SUBSTRINGS
        if normalized_term in text or compact_term in compact
    ]
    reasons.extend(
        f"regex:{pattern.pattern}"
        for pattern in DIRECT_RISK_REGEXES
        if pattern.search(text)
    )
    # General player performance criticism is allowed, but a player's name
    # combined with strong profanity remains a review candidate under the
    # confirmed direct-player-disparagement policy.
    if (
        any(name in text for name in PLAYER_NAMES)
        and any(term in text or term in compact for term in PLAYER_PERFORMANCE_TERMS)
        and any(term in text or term in compact for term in STRONG_PROFANITY_TERMS)
    ):
        reasons.append("context:strong_profanity_player_criticism")
    return reasons


def insert_allow_once(
    conn: sqlite3.Connection,
    *,
    existing_keys: set[tuple[str, str, str, str]],
    streamer_id: str,
    user_id: str | None,
    message: str,
    source: str,
    ts: float,
    created_at: str,
) -> None:
    key = (streamer_id, user_id or "", message, source)
    if key in existing_keys:
        return
    conn.execute(
        """
        INSERT INTO labeled_messages(streamer_id, user_id, message, label, source, ts, created_at)
        VALUES (?, ?, ?, 0, ?, ?, ?)
        """,
        (streamer_id, user_id, message, source, ts, created_at),
    )
    existing_keys.add(key)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=Path("data/moderation.db"))
    parser.add_argument("--streamer-id", default="aflol")
    parser.add_argument("--min-id", type=int, required=True)
    parser.add_argument("--max-id", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    try:
        rows = [
            dict(row)
            for row in conn.execute(
                """
                SELECT id, streamer_id, user_id, message, ts, created_at
                FROM raw_chat_messages
                WHERE streamer_id = ?
                  AND id BETWEEN ? AND ?
                  AND NOT EXISTS (
                      SELECT 1
                      FROM raw_chat_reviews review
                      WHERE review.raw_id = raw_chat_messages.id
                        AND review.decision IN ('caution', 'hold', 'block')
                  )
                  AND (
                        moderation_level IS NULL
                        OR (moderation_level = 'allow' AND label_source = 'codex_direct_safe_ok')
                      )
                ORDER BY id
                """,
                (args.streamer_id, args.min_id, args.max_id),
            )
        ]
    finally:
        conn.close()

    candidates: list[dict] = []
    safe_rows: list[dict] = []
    for row in rows:
        reasons = risk_reasons(str(row["message"]))
        if int(row["id"]) in MANUAL_REVIEW_IDS:
            reasons.append("codex_direct_review")
        if int(row["id"]) in MANUAL_SAFE_IDS:
            reasons = []
        item = {
            **row,
            "group_key": normalize_group_text(str(row["message"])),
            "review_reasons": reasons,
        }
        (candidates if reasons else safe_rows).append(item)

    summary = {
        "streamer_id": args.streamer_id,
        "min_id": args.min_id,
        "max_id": args.max_id,
        "unconfirmed_rows": len(rows),
        "safe_rows": len(safe_rows),
        "candidate_rows": len(candidates),
        "candidate_unique_groups": len({row["group_key"] for row in candidates}),
        "reason_counts": dict(
            Counter(
                reason.split(":", 1)[0]
                for row in candidates
                for reason in row["review_reasons"]
            )
        ),
        "uses_model_scores": False,
        "uses_prior_ai_labels": False,
    }
    payload = {
        "summary": summary,
        "candidates": candidates,
        "safe_ids": [row["id"] for row in safe_rows],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    applied_safe = 0
    marked_candidates = 0
    if args.apply:
        now = datetime.now(timezone.utc).isoformat()
        conn = sqlite3.connect(args.db, timeout=30)
        try:
            conn.execute("BEGIN IMMEDIATE")
            direct_source = "codex_direct_safe_ok"
            global_source = f"codex_direct_safe_ok:{args.streamer_id}"
            existing_keys = {
                (str(streamer_id), str(user_id), str(message), str(source))
                for streamer_id, user_id, message, source in conn.execute(
                    """
                    SELECT streamer_id, COALESCE(user_id, ''), message, source
                    FROM labeled_messages
                    WHERE label = 0
                      AND (
                            (streamer_id = ? AND source = ?)
                            OR (streamer_id = 'global' AND source = ?)
                          )
                    """,
                    (args.streamer_id, direct_source, global_source),
                )
            }
            for row in safe_rows:
                current = conn.execute(
                    "SELECT moderation_level FROM raw_chat_messages WHERE id = ?",
                    (row["id"],),
                ).fetchone()
                if current is None or current[0] is not None:
                    continue
                insert_allow_once(
                    conn,
                    existing_keys=existing_keys,
                    streamer_id=args.streamer_id,
                    user_id=row["user_id"],
                    message=row["message"],
                    source=direct_source,
                    ts=float(row["ts"]),
                    created_at=now,
                )
                insert_allow_once(
                    conn,
                    existing_keys=existing_keys,
                    streamer_id="global",
                    user_id=row["user_id"],
                    message=row["message"],
                    source=global_source,
                    ts=float(row["ts"]),
                    created_at=now,
                )
                conn.execute(
                    """
                    UPDATE raw_chat_messages
                    SET label = 0,
                        label_source = 'codex_direct_safe_ok',
                        moderation_level = 'allow',
                        labeled_at = ?
                    WHERE id = ? AND moderation_level IS NULL
                    """,
                    (now, row["id"]),
                )
                applied_safe += 1

            for row in candidates:
                changed = conn.execute(
                    """
                    UPDATE raw_chat_messages
                    SET ai_label = 'ambiguous',
                        ai_reason = 'codex_direct_review: 주의·제재 수동 검수 필요',
                        ai_labeled_at = ?
                    WHERE id = ? AND moderation_level IS NULL
                    """,
                    (now, row["id"]),
                ).rowcount
                marked_candidates += changed
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    print(
        json.dumps(
            {
                **summary,
                "applied_safe": applied_safe,
                "marked_candidates": marked_candidates,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
