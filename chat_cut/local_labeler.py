from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(slots=True)
class LocalLabel:
    label: str
    reason: str


_LAUGH_RE = re.compile(r"^[ㅋㅎㅠㅜ!?.,\s/()~\-_=+ㄷㅅㅇㅈㅉㅊ;:]+$")
_EMOTE_RE = re.compile(r"^/[가-힣A-Za-z0-9_!?.\s]+/$")

_SEVERE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), reason)
    for pattern, reason in [
        (r"느금|느개비|애미|애비|니애미|니엄마|패드립", "패드립/가족 비하"),
        (r"뒤져|뒤지[라겠]|죽어라|자살해|꺼져라", "죽음/자해 권유 또는 강한 공격"),
        (r"장애인|장애련|장애새끼|정신병자", "장애/질병 비하"),
        (r"씹새|씨발년|개새끼|새끼야|병신새끼|미친년", "명확한 욕설/인신공격"),
        (r"틀딱|급식충|한남|한녀|짱깨|쪽바리|흑형비하", "집단 비하 표현"),
        (r"응줌|페까|티갈|슼갈|젠첩|담민이|그팬덤", "팬덤 비하/멸칭"),
        (r"벤치혁|명제미드|똥받이|똥싼|버스탄오너|버스만타", "선수 비하성 별명/조롱"),
        (r"테디.*버렸.*못하니까|못하니까.*버렸", "선수 방출/기용 조롱"),
        (r"90키로|(?<!안)(?<!근육)돼지|멸치", "신체/외모 비하"),
        (r"꺼지세요|나가라\s*좀|방송\s*접어|은퇴해라", "방송인/참여자 퇴출 요구"),
    ]
)

_AMBIGUOUS_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), reason)
    for pattern, reason in [
        (r"병신|븅신|ㅂㅅ|ㅄ|개못|존못", "비하 가능성이 있는 경기/대상 평가"),
        (r"쓰레기|버러지|벌레|짐승|저능아|빡대가리|대가리", "대상 불명의 인신공격 가능성"),
        (r"미친놈|미친|돌았|도라이|또라이|정신나", "강한 표현이나 대상/맥락 불명"),
        (r"뇌절|억까|분탕|어그로|갈드컵|갈라치기", "분탕/비꼼 가능성"),
        (r"역겹|역하다|듣기싫", "혐오성 비난 가능성"),
        (r"굶겼|살쪘|(?<!안)돼지|멸치|못생|얼굴|와꾸", "외모/신체 조롱 가능성"),
        (r"ㄴㅈ|노잼|재미없|개노잼", "방송 진행 비하 가능성"),
        (r"쟤|얘|저새끼|저놈|저년|저 사람", "대상 지칭 조롱 가능성"),
    ]
)

_OK_HINTS = (
    "ㄷㄷ",
    "ㅅㅅ",
    "화이팅",
    "큰거온다",
    "대상혁",
    "도황",
    "젠지",
    "한화",
    "티원",
    "브리온",
    "롤리나잇",
    "ewc",
    "bo5",
)


def _compact(message: str) -> str:
    return re.sub(r"\s+", "", message.strip().lower())


def label_chat_locally(message: str) -> LocalLabel:
    text = message.strip()
    compact = _compact(text)
    if not compact:
        return LocalLabel("ambiguous", "빈 채팅")

    for pattern, reason in _SEVERE_PATTERNS:
        if pattern.search(compact):
            return LocalLabel("ng", reason)

    if _EMOTE_RE.match(text) or _LAUGH_RE.match(text):
        return LocalLabel("ok", "웃음/감탄/이모티콘성 정상 반응")

    if len(compact) <= 2:
        return LocalLabel("ok", "짧은 감탄/반응")

    for hint in _OK_HINTS:
        if hint.lower() in compact:
            return LocalLabel("ok", "경기/방송 흐름에 대한 정상 반응")

    for pattern, reason in _AMBIGUOUS_PATTERNS:
        if pattern.search(compact):
            return LocalLabel("ambiguous", reason)

    return LocalLabel("ok", "명확한 비하/분탕 표현 없음")
