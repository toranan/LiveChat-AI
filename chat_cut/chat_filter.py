from __future__ import annotations

import re

# 안전한 자음 반응어 (욕설과 무관한 단어들)
_SAFE_CONSONANT_TOKENS = {
    "ㅇㅈ", "ㄴㄴ", "ㄹㅇ", "ㄷㄷ", "ㅅㅅ", "ㄱㄱ", "ㅊㅊ", "ㅇㅇ",
    "ㄳ", "ㄱㅅ", "ㄱㅊ", "ㅍㅌㅊ", "ㅇㅋ", "ㄴㅇㅅ", "ㅎㄷㄷ",
    "ㄹㅇㅋ", "ㄹㅇㄷ", "ㅇㅈㄷ", "ㄱㄷ", "ㅂㄷ", "ㅂㄷㅂㄷ",
    "ㅎㅇ", "ㅂㅇ", "ㄱㅇ", "ㅈㄱ", "ㄲㅂ",
}

# 무해한 한국어 단어 (단독 또는 조합으로 쓰일 때)
_SAFE_WORDS = {
    # 감탄/반응
    "대박", "진짜", "실화", "헐", "헉", "완전", "개",
    "레전드", "레전", "굿", "굿굿", "굿굿굿",
    "ㄷㅗㄷ", "도ㄷ", "돋네", "돋는다",
    # 웃음 관련
    "웃겨", "웃기다", "웃기네", "웃기노", "웃김",
    "개웃겨", "개웃김", "개웃기네",
    "ㅋ", "ㅎ",
    # 긍정/동의
    "맞아", "맞다", "맞지", "맞네", "맞음",
    "좋다", "좋네", "좋아", "좋음",
    "그렇구나", "그렇지", "그렇네",
    "오진다", "오지네", "쩐다", "쩌네",
    # 짧은 반응
    "와", "오", "아", "어", "우", "이야",
    "왜", "뭐", "어", "응", "음",
    "진짜?", "실화?", "대박!",
    # 응원
    "화이팅", "파이팅", "화이링",
    "잘한다", "잘했다", "잘하네", "잘함",
    "ㄳ", "감사", "고마워",
    # 기타 채팅 반응
    "ㄱ", "ㄴ",
    "ok", "OK", "gg", "GG",
    "lol", "lmao",
}

# 단일 토큰이 "무해한 노이즈"인지 판단
_RE_PURE_LAUGH  = re.compile(r'^[ㅋ]{2,}$|^[ㅎ]{2,}$')
_RE_PURE_TEARS  = re.compile(r'^[ㅜㅠ]{2,}$')
_RE_NUMBERS     = re.compile(r'^\d{1,6}$')
_RE_SINGLE      = re.compile(r'^.$')
_RE_REPEAT      = re.compile(r'^(.)\1{2,}$')


def _is_noise_token(token: str) -> bool:
    if not token:
        return True
    if token in _SAFE_CONSONANT_TOKENS:
        return True
    if token in _SAFE_WORDS:
        return True
    if _RE_PURE_LAUGH.match(token):
        return True
    if _RE_PURE_TEARS.match(token):
        return True
    if _RE_NUMBERS.match(token):
        return True
    if _RE_SINGLE.match(token):
        return True
    if _RE_REPEAT.match(token):
        return True
    return False


def should_skip(message: str) -> bool:
    """
    True  → 모든 토큰이 노이즈 → API 판단 불필요
    False → 실제 내용 있음 → 분류기로 전달
    """
    m = message.strip()
    if not m:
        return True
    return all(_is_noise_token(t) for t in m.split())
