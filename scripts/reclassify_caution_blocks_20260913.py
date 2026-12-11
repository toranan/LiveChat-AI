#!/usr/bin/env python3
"""Promote only policy-confirmed caution rows to block.

This pass is deliberately asymmetric: it never turns a caution into allow and
does not resolve the policy's lane-difference, gameplay-sarcasm, unknown-alias,
or quotation queues.  The classifier uses target + meaning guards so a token
inside praise, gameplay, or anti-harassment text is not treated as a ban word.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "moderation.db"
DEFAULT_BACKUP = ROOT / "data" / "moderation.before_caution_policy_recheck_20260913.db"
SOURCE = "caution_policy_recheck_20260913"


PLAYER_TERMS = (
    "페이커", "상혁", "도란", "쵸비", "오너", "구마유시", "구마", "케리아",
    "룰러", "제카", "캐니언", "카나비", "쇼메이커", "쇼메", "딜라이트", "딜라",
    "페이즈", "바이퍼", "루시드", "시우", "제우스", "기인", "듀로", "피넛",
    "리헨즈", "비디디", "커즈", "에이밍", "베릴", "클로저", "불독", "테디",
    "스매쉬", "스매시", "퍼펙트", "랩터", "태윤", "프린스",
)
ROLE_TERMS = ("선수", "미드", "원딜", "정글", "탑", "서폿", "오더")
TEAM_TERMS = ("티원", "t1", "젠지", "한화", "한화생명", "딮기", "디플러스", "dk", "농심", "브리온")
CASTER_TERMS = ("해설", "클템", "용준", "아나운서", "인터뷰어")
FANDOM_TERMS = ("팬덤", "팬들", "티원팬", "젠지팬", "한화팬", "타팀팬")
FANDOM_SLURS = (
    "슼갈", "젠첩", "티갈", "응줌", "응줌마", "티줌마", "담갈", "페독",
    "페까", "쵸독", "쵸맘", "무관견", "담요충",
)

DIRECT_INSULTS = (
    "병신", "ㅂㅅ", "ㅄ", "쓰레기", "버러지", "벌레새끼", "틀딱", "노답",
    "폐급", "빡대가리", "지능없", "사람아니", "인간아니", "찐따", "오크",
)
ROLL_SLURS = ("무관", "범인", "고혈", "먹튀", "원툴", "버스충")
HOSTILE_SWEARS = ("ㅈ같", "좆같", "쳐발", "뒤지누", "뒤져라", "꺼져", "닥쳐", "사형")
PRAISE_MARKERS = ("존나잘", "ㅈㄴ잘", "개잘", "씹캐리", "고트", "goat", "미쳤다", "잘했다", "잘하네")
ANTI_HARASSMENT = (
    "욕하지마", "욕하지말", "욕하지마세요", "비하하지마", "비하하지말",
    "비하하지마세요", "그런말하지마", "그런말하지말", "혐오하지마",
)

CONFIRMED_ALIASES = (
    "똥란", "쵸비행동", "구버러지", "공상이", "공룡상혁",
    "병시드", "범인혁", "무관혁", "구재앙", "쓰레매쉬",
)

POLITICAL_TERMS = (
    "이재명", "윤석열", "문재인", "노무현", "박근혜", "민주당", "국민의힘",
    "국힘", "윤어게인", "윤again", "탄핵", "윤카", "빨갱이", "좌파", "우파",
)

SEXUAL_TERMS = ("섹스", "야동", "꼴리", "슴가", "하앙", "뷰릇", "벗겨", "핥아")
BODY_TERMS = ("가슴", "몸매", "골반", "허벅지", "엉덩이")
BODY_EVAL = ("크다", "작다", "좋다", "보인다", "파였", "ㄷㄷ", "야하")
IDENTITY_SLURS = ("아줌마", "줌마", "노괴", "한남", "유부녀", "여경", "롤대남")
APPEARANCE_TERMS = ("못생", "와꾸", "면상", "뚱뚱", "살빼", "마빡", "돼지")

LANE_DIFF_RE = re.compile(r"(?:미드|원딜|정글|탑|바텀|서폿|ㅁㄷ|ㅇㄷ|ㅈㄱ|ㅂㅌ|ㅅㅍ).*?(?:차이|ㅊㅇ)")
POLITICAL_JJIT_RE = re.compile(r"^찢[?!.ㅋㅎㄷ\s]*$")
GAY_SLUR_RE = re.compile(r"(?:게이들|게이냐|게이새끼|게이ㅅㄲ)")


def forms(message: str) -> tuple[str, str, str]:
    text = unicodedata.normalize("NFC", message).casefold().strip()
    compact = re.sub(r"\s+", "", text)
    squashed = re.sub(r"[^0-9a-z가-힣ㄱ-ㅎㅏ-ㅣ]+", "", compact)
    return text, compact, squashed


def has_any(text: str, terms: tuple[str, ...]) -> bool:
    return any(term in text for term in terms)


def result(category: str, reason: str) -> tuple[str, str]:
    return category, reason


def classify_block(message: str) -> tuple[str, str] | None:
    text, compact, squashed = forms(message)
    if not squashed:
        return None

    praise = has_any(compact, PRAISE_MARKERS)
    anti_harassment = has_any(compact, ANTI_HARASSMENT)
    player_target = has_any(compact, PLAYER_TERMS)
    role_target = has_any(compact, ROLE_TERMS)
    team_target = has_any(compact, TEAM_TERMS)
    caster_target = has_any(compact, CASTER_TERMS)
    fandom_target = has_any(compact, FANDOM_TERMS)
    targeted = player_target or role_target or team_target or caster_target or fandom_target
    game_object = has_any(compact, (
        "궁", "스킬", "밴픽", "벤픽", "플레이", "챔프", "챔피언", "아이템", "템",
        "룰루", "사일러스", "아리", "요네", "루시안", "문도", "초가스", "텔", "점멸",
    ))

    # Explicit allowed lexical guards from the policy.
    if has_any(compact, ("금융실명제", "무관중", "무관계", "업무관", "전혀무관")):
        return None
    if has_any(compact, ("페일러스", "감동란", "도련님", "탐욕혁", "바구태")) and not has_any(compact, DIRECT_INSULTS + HOSTILE_SWEARS):
        return None

    # Actual politics is blocked even when phrased as a short name or meme.
    if has_any(compact, POLITICAL_TERMS) or "운지" in compact or POLITICAL_JJIT_RE.fullmatch(text):
        return result("political_content", "실제 정치인·정당·정치 멸칭 또는 정치 사망 조롱")

    # Confirmed stable LoL aliases and repeated harassment symbols.
    gapless = compact.replace("ㅡ", "")
    if has_any(gapless, CONFIRMED_ALIASES):
        return result("player_derogatory_label", "사용자 확정 이력이 있는 선수 멸칭")
    if has_any(compact, ("즙", "담요", "매미")):
        return result("confirmed_harassment_symbol", "사용자가 제재로 확정한 반복 괴롭힘 표현")
    if "명제" in compact and "금융실명제" not in compact:
        return result("myeongje", "사용자 확정: 명제 및 표기 변형은 제재")
    if "벤치" in compact or "밴치" in compact:
        if anti_harassment or has_any(compact, ("벤치이력", "벤치였", "벤치경험")):
            return None
        return result("bench_mockery", "사용자 확정: 벤치·벤치 미드 조롱은 제재")
    if compact in {"길태", "산독기"}:
        return result("other_broadcaster_disparagement", "사용자 확정 타 방송인 멸칭")

    # Bare lane-difference remains caution. Only superlative or strong-swear variants move.
    lane_diff = bool(LANE_DIFF_RE.search(gapless))
    quoted_lane_diff = has_any(compact, ("라고", "라하면", "어쩌고", "쓰면", "드립", "말하는"))
    if lane_diff and not quoted_lane_diff:
        if "역대급" in gapless:
            return result("lane_diff_superlative", "사용자 확정: 역대급 라인 차이는 강한 선수 비하")
        if has_any(compact, ("ㅈㄴ", "존나", "좆나", "ㅈ대", "좆되")):
            return result("lane_diff_with_profanity", "라인 차이에 강한 욕설성 강조가 결합됨")

    # Sexual objectification and person-directed pose requests.
    if has_any(compact, SEXUAL_TERMS):
        return result("sexual_content", "명시적 성적 표현")
    if has_any(compact, BODY_TERMS) and has_any(compact, BODY_EVAL):
        return result("sexual_objectification", "실존 인물의 신체를 성적으로 평가")
    pose_target = has_any(compact, ("누나", "언니", "아나운서", "인터뷰어"))
    pose_request = has_any(compact, ("만세해", "팔들어", "팔올려", "팔을들", "팔을올"))
    if pose_target and pose_request:
        return result("sexual_pose_request", "화면 인물에게 신체 노출성 자세를 요구")

    # Gender/age/marital-status attacks and explicit group slurs.
    if has_any(compact, IDENTITY_SLURS) and not anti_harassment:
        return result("gender_age_identity_disparagement", "성별·나이·혼인 상태를 이용한 비하 또는 대상화")
    if GAY_SLUR_RE.search(compact) and "게이밍" not in compact and not anti_harassment:
        return result("sexual_orientation_disparagement", "성적 지향 표현을 집단 비하로 사용")

    # Family harassment, self-harm encouragement, and real-person violence frames.
    if has_any(compact, ("애미", "느금", "엄마돌려", "엄마내놔")):
        return result("family_harassment", "가족을 끌어들인 직접 괴롭힘")
    self_harm = has_any(compact, ("자살해", "자살안", "살자안함", "살자해"))
    targeted_death = has_any(compact, ("나가죽어라", "그냥뒤져라")) or (
        (player_target or caster_target or fandom_target) and has_any(compact, ("죽어라", "뒤져라"))
    )
    if self_harm or targeted_death:
        return result("self_harm_or_death_harassment", "사람에게 자해·죽음을 권유하거나 비꼼")
    hostile_execution = has_any(compact, ("배신자", "배신즈", "처단해", "처단하", "처형해", "처형하", "사형"))
    if (player_target or caster_target) and hostile_execution:
        return result("violence_or_betrayal_harassment", "실존 인물에게 배신·처형 프레임을 부여")

    # Fandom and chat-user attacks. Anti-harassment without a slur stays out.
    if has_any(compact, FANDOM_SLURS):
        return result("fandom_disparagement", "특정 팬덤 멸칭 사용")
    group_attack = has_any(compact, ("열등감", "버러지", "ㅂㅅ", "ㅄ", "병신", "수준", "오열", "ㅂㄷ", "발작"))
    if fandom_target and group_attack and not anti_harassment:
        return result("fandom_disparagement", "팬덤의 성향·수준을 부정적으로 일반화하거나 조롱")
    if has_any(compact, ("채팅수준", "채팅레전드", "댓글수준", "왜화나셨어요", "투명하네")) and not anti_harassment:
        return result("chat_user_disparagement", "채팅 이용자 개인·집단을 비꼬거나 낮춰 표현")
    if has_any(compact, ("니들", "너네", "새끼들아")) and group_attack and not praise:
        return result("chat_user_disparagement", "채팅 참여자를 집단으로 직접 모욕")

    # Direct insults. Praise and explicit anti-harassment contexts are excluded.
    direct_insult = has_any(compact, DIRECT_INSULTS)
    short_implied_person = direct_insult and len(squashed) <= 10 and not game_object
    group_vocative = has_any(compact, ("니들", "너네", "새끼들아"))
    if direct_insult and (targeted or short_implied_person or group_vocative or not game_object) and not praise and not anti_harassment:
        return result("direct_insult", "사람 또는 집단을 향한 명확한 직접 욕설·멸칭")

    # Strong profanity is blocked only when a real player/team/caster/fandom target is present.
    if targeted and has_any(compact, HOSTILE_SWEARS) and not praise and not anti_harassment:
        # Keep explicit in-game death/engage descriptions out unless the wording is an imperative.
        if has_any(compact, ("왜뒤지러", "뒤지러감", "왜죽으러", "죽으러감")):
            return None
        return result("targeted_hostile_swearing", "선수·팀·해설·팬덤을 강한 욕설로 공격")
    if player_target and has_any(compact, ("ㅈㄴ못", "존나못", "좆나못")):
        return result("player_performance_hostile_swearing", "선수 이름과 강한 욕설성 경기력 공격이 결합됨")

    # Player career/status degradation and national-team or military mockery.
    career_attack = has_any(compact, (
        "방출해", "방출하", "방출가자", "은퇴해", "은퇴하", "2군가", "2군보내",
        "나가라", "꺼져", "쳐내", "명단제외", "굿바이",
    ))
    if player_target and career_attack and not has_any(compact, ("무슨뜻", "뭔뜻", "설명", "사실")):
        return result("player_career_disparagement", "선수의 방출·은퇴·2군행 등 경력 퇴출을 조롱하거나 요구")
    if "국대" in compact and has_any(compact, ("저딴", "저게", "수준", "맞냐", "왜", "벤치", "못")) and "국대선발" not in compact:
        return result("national_team_mockery", "국가대표 자격·선발을 이용해 선수를 조롱")
    if player_target and "군대" in compact and has_any(compact, ("가라", "가자", "잘가", "입대")):
        return result("military_mockery", "군 복무를 이용해 선수 경력을 조롱")

    # Stable LoL degradation terms require a player/role target, except unambiguous 무관/범인 labels.
    if "무관" in compact and not anti_harassment:
        return result("player_achievement_disparagement", "무관 경력을 이용한 선수 조롱")
    if "범인" in compact and not has_any(compact, ("범인아니", "범인은아니", "범인아님")) and not anti_harassment:
        return result("player_blame_label", "선수·포지션을 범인으로 낙인찍는 표현")
    if (player_target or role_target) and has_any(compact, ROLL_SLURS) and not anti_harassment:
        return result("player_slang_disparagement", "선수를 롤판 멸칭으로 낮춰 부름")
    if player_target and "시치" in compact:
        return result("player_slang_disparagement", "선수 이름에 책임 전가형 멸칭을 결합")

    # Appearance attacks require a person target or a clearly person-directed predicate.
    person_directed_appearance = player_target or caster_target or has_any(compact, ("쟤", "얘", "누나", "언니", "얼굴"))
    if has_any(text, APPEARANCE_TERMS) and person_directed_appearance and not anti_harassment:
        return result("appearance_disparagement", "실존 인물의 외모·신체 특징을 낮춰 표현")

    # Confirmed player-comparison structures that lower one side.
    mentioned_players = {term for term in PLAYER_TERMS if term in compact}
    implicit_comparison = has_any(compact, ("였으면", "말고다른사람", "빼고다")) and len(mentioned_players) >= 1
    explicit_comparison = has_any(compact, ("보다잘", "보다낫")) and len(mentioned_players) >= 2
    if (implicit_comparison or explicit_comparison) and not praise:
        return result("player_comparison_disparagement", "선수 비교를 이용해 한쪽 선수를 낮춤")

    # Team existence/achievement ridicule, not ordinary current-game criticism.
    if team_target and has_any(compact, ("절대우승못", "우승못해", "팬많은것말고", "ㅈ도없는팀", "멸망해", "멸망각")):
        return result("team_disparagement", "팀의 존재 가치·성과를 단정적으로 깎아내려 조롱")

    # Confirmed caster/other-broadcaster attacks.
    if caster_target and has_any(compact, ("편파", "역겹", "수준떨어", "듣보")) and has_any(compact, ("뒤지", "역겹", "ㅈ같", "수준떨어", "듣보")):
        return result("caster_disparagement", "해설자·진행자를 적대적 욕설로 공격")
    if has_any(compact, ("김민교snl개그맨아님", "김민교여자bj임", "이상호병걸렸음")):
        return result("other_broadcaster_disparagement", "사용자 확정 타 방송인 비하 사례")

    return None


def load_candidates(db_path: Path) -> list[dict[str, object]]:
    with sqlite3.connect(db_path, timeout=60) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT id, streamer_id, user_id, message, ts
            FROM raw_chat_messages
            WHERE moderation_level = 'caution' AND label IS NULL
            ORDER BY id
            """
        ).fetchall()

    candidates: list[dict[str, object]] = []
    for row in rows:
        decision = classify_block(str(row["message"]))
        if decision is None:
            continue
        category, reason = decision
        item = dict(row)
        item.update(category=category, reason=reason)
        candidates.append(item)
    return candidates


def backup_database(db_path: Path, backup_path: Path) -> None:
    if backup_path.exists():
        raise FileExistsError(f"backup already exists: {backup_path}")
    with sqlite3.connect(db_path, timeout=60) as source, sqlite3.connect(backup_path) as target:
        source.backup(target)


def insert_label_once(
    conn: sqlite3.Connection,
    *,
    streamer_id: str,
    user_id: str | None,
    message: str,
    ts: float,
    source: str,
    now: str,
) -> None:
    exists = conn.execute(
        """
        SELECT 1 FROM labeled_messages
        WHERE streamer_id = ?
          AND COALESCE(user_id, '') = COALESCE(?, '')
          AND message = ? AND label = 1 AND source = ? AND ts = ?
        LIMIT 1
        """,
        (streamer_id, user_id, message, source, ts),
    ).fetchone()
    if exists is None:
        conn.execute(
            """
            INSERT INTO labeled_messages(streamer_id,user_id,message,label,source,ts,created_at)
            VALUES(?,?,?,?,?,?,?)
            """,
            (streamer_id, user_id, message, 1, source, ts, now),
        )


def apply_candidates(db_path: Path, candidates: list[dict[str, object]]) -> tuple[int, int]:
    now = datetime.now(timezone.utc).isoformat()
    applied = 0
    skipped = 0
    with sqlite3.connect(db_path, timeout=60) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for item in candidates:
            raw_id = int(item["id"])
            changed = conn.execute(
                """
                UPDATE raw_chat_messages
                SET label = 1, label_source = ?, moderation_level = 'block', labeled_at = ?
                WHERE id = ? AND moderation_level = 'caution' AND label IS NULL
                """,
                (SOURCE, now, raw_id),
            ).rowcount
            if changed != 1:
                skipped += 1
                continue

            categories = json.dumps(
                [str(item["category"]), "caution_policy_recheck"],
                ensure_ascii=False,
            )
            conn.execute(
                """
                INSERT INTO raw_chat_reviews(
                    raw_id,categories,severity,confidence,decision,reason,reviewer,reviewed_at
                ) VALUES(?,?,?,?,?,?,?,?)
                ON CONFLICT(raw_id) DO UPDATE SET
                    categories=excluded.categories,
                    severity=excluded.severity,
                    confidence=excluded.confidence,
                    decision=excluded.decision,
                    reason=excluded.reason,
                    reviewer=excluded.reviewer,
                    reviewed_at=excluded.reviewed_at
                """,
                (
                    raw_id, categories, "high", 0.995, "block", str(item["reason"]),
                    SOURCE, now,
                ),
            )
            insert_label_once(
                conn,
                streamer_id=str(item["streamer_id"]),
                user_id=str(item["user_id"]) if item["user_id"] is not None else None,
                message=str(item["message"]),
                ts=float(item["ts"]),
                source=SOURCE,
                now=now,
            )
            insert_label_once(
                conn,
                streamer_id="global",
                user_id=str(item["user_id"]) if item["user_id"] is not None else None,
                message=str(item["message"]),
                ts=float(item["ts"]),
                source=f"{SOURCE}:{item['streamer_id']}",
                now=now,
            )
            applied += 1
        conn.commit()
    return applied, skipped


def current_counts(db_path: Path) -> dict[str, int]:
    with sqlite3.connect(db_path, timeout=60) as conn:
        return {
            str(level or "null"): int(count)
            for level, count in conn.execute(
                "SELECT moderation_level, COUNT(*) FROM raw_chat_messages GROUP BY moderation_level"
            )
        }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--backup", type=Path, default=DEFAULT_BACKUP)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--samples-per-category", type=int, default=12)
    args = parser.parse_args()

    before = current_counts(args.db)
    candidates = load_candidates(args.db)
    category_counts = Counter(str(item["category"]) for item in candidates)
    samples: dict[str, list[str]] = defaultdict(list)
    for item in candidates:
        category = str(item["category"])
        if len(samples[category]) < args.samples_per_category:
            samples[category].append(str(item["message"]))

    print(json.dumps({
        "mode": "apply" if args.apply else "preview",
        "before": before,
        "candidate_count": len(candidates),
        "category_counts": category_counts,
        "samples": samples,
    }, ensure_ascii=False, indent=2))

    if not args.apply:
        return
    backup_database(args.db, args.backup)
    applied, skipped = apply_candidates(args.db, candidates)
    print(json.dumps({
        "applied": applied,
        "skipped_concurrent_changes": skipped,
        "backup": str(args.backup),
        "after": current_counts(args.db),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
