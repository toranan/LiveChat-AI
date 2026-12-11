#!/usr/bin/env python3
"""Classify clear policy cases before 2026-09-12; leave only real edge cases held."""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"
CUTOFF = "2026-09-12T00:00:00+00:00"
PLAYER_TERMS = ("페이커", "상혁", "도란", "쵸비", "오너", "구마", "케리아", "룰러", "제카", "캐니언", "카나비", "쇼메", "스매쉬", "스매시", "스메쉬", "응매쉬", "딜라이트", "딜라", "페이즈", "바이퍼", "루시드", "시우", "제우스", "제으스", "테디", "기인", "듀로", "랩터", "커즈", "빅라", "태윤", "프린스", "씨맥", "엄티", "퍼팩트", "구버지", "물로크", "귀맵", "그탑진")
TEAM_TERMS = ("티원", "t1", "젠지", "한화", "딮기", "dk", "농심", "브리온")
FANDOM_TERMS = ("팬덤", "팬들", "티원팬", "젠지팬", "슼갈", "젠첩", "응줌", "응줌마", "페까", "페독", "담갈", "한줌")
HARSH = ("병신", "ㅂㅅ", "ㅄ", "새끼", "ㅈ같", "좆같", "쳐발", "뒤지", "쓰레기", "노답", "폐급", "꺼져", "방출", "나가라", "사형", "닥쳐")
DIRECT_SWEARS = ("ㅅㅂ", "시발", "씨발", "ㅆㅂ", "지랄", "좆", "ㅈ같", "좆같")
# These are personal/status attacks, unlike "궁이 아쉽다" or "던지네".
PERSONAL_DEGRADATION = (
    "무관", "범인", "원툴", "먹튀", "고혈", "재앙", "개그맨",
    "프로맞", "프로가맞", "노사람", "사람아니", "사람아님", "사람맞", "인간아니", "인간임", "빡대가리", "게임지능없",
    "은퇴", "2군급", "롤접", "롤을접", "가서자", "쳐자", "잘하는게뭐",
    "하는게뭐", "자격미달", "한계", "최악", "무쓸모", "버스만타", "버스탔", "버스를탄",
)
TEAM_OR_FANDOM_DEGRADATION = (
    "보약", "맛집", "시종", "분탕", "팬수준", "팬덤수준",
    "티원콘평균", "딮기맘", "슼갈", "젠첩", "티갈", "쵸독", "쵸맘",
)
CHAMPION_TERMS = (
    "사일러스", "애니비아", "아리", "알리", "바드", "오공", "제이스", "라이즈",
    "파이크", "카시", "카시오페아", "요네", "리신", "키아나", "카르마", "스카너",
    "초가스", "갈리오", "신드라", "나르", "레나타", "아칼리", "케틀", "케이틀린",
    "루시안", "루샨", "이렐", "제리", "자야", "칼리", "아지르", "바이",
    "카이사", "카이샤", "베인", "탈리야", "마오", "이즈", "럼블", "사이온", "빵테", "빅토르", "유나라", "사일", "그웬", "자르반", "문도", "암베사", "트페", "트런들", "블츠", "판테", "노틸", "나피리", "오리아나", "오리",
)
GAMEPLAY_CRITICISM = (
    "못하", "던지", "죽", "솔킬", "답답", "정신차", "뭐하", "왜저러",
    "아무것도안", "구멍", "개못", "개답답", "개발리", "꼬라지", "운영",
    "한타", "스킬", "궁", "강타", "라인전", "cs", "픽", "밴픽", "플", "텔", "1인분", "뇌절",
)
POLITICAL = ("이재명", "윤석열", "문재인", "노무현", "박근혜", "민주당", "국민의힘", "국힘", "윤어게인", "윤어게인", "탄핵", "윤카", "대선", "빨갱", "좌파", "우파", "친북", "윤again", "윤여게인", "윤어걱인")
LANE_DIFF = re.compile(r"(?:미드|원딜|정글|탑|바텀|서폿|ㅁㄷ|ㅇㄷ|ㅈㄱ|ㅌ|ㅂㅌ|ㅅㅍ)\W*차\W*이|[ㅁㅇㅈㅌㅂㅅ]ㄷㅊㅇ")
SUPER_LANE_DIFF = re.compile(r"역대급.{0,8}(?:차\W*이|ㅊㅇ)")
LANE_MARKERS = ("미드차이", "원딜차이", "정글차이", "탑차이", "바텀차이", "서폿차이", "ㅁㄷㅊㅇ", "ㅇㄷㅊㅇ", "ㅈㄱㅊㅇ", "ㅌㅊㅇ", "ㅂㅌㅊㅇ", "ㅅㅍㅊㅇ")


def normalized(value: str) -> tuple[str, str]:
    # NFC preserves compatibility jamo used in LoL shorthand such as ㅇㄷㅊㅇ.
    text = unicodedata.normalize("NFC", value).casefold()
    return text, re.sub(r"\s+", "", text)


def classify(message: str) -> tuple[str, str, str] | None:
    text, compact = normalized(message)
    # High-precision lexical exceptions. These prevent Korean word fragments
    # from being mistaken for standalone abuse/politics/sexual expressions.
    if any(term in compact for term in ("무관중", "무관계", "업무관", "전혀무관")):
        return ("normal", "lexical_false_positive_guard", "무관 멸칭이 아닌 합성어·일반 표현")
    if "국대선발" in compact or "국가대표선발" in compact:
        return ("normal", "sports_selection_context", "정치 대선이 아닌 국가대표 선발 문맥")
    if any(term in compact for term in ("두명제", "세명제", "몇명제")):
        return ("normal", "lexical_false_positive_guard", "명제 멸칭이 아닌 인원수 뒤의 이름")
    if "시종일관" in compact:
        return ("normal", "lexical_false_positive_guard", "팀 멸칭 시종이 아닌 일반 부사")
    if "범인" in compact and any(term in compact for term in ("범인아니", "범인은아니", "범인아님", "범인아닙")):
        return ("normal", "anti_disparagement", "범인 지목을 부정하는 문장")
    if "무관" in compact and any(term in compact for term in ("무슨무관", "무관아니", "무관아님", "무관아닙")):
        return ("normal", "anti_disparagement", "무관 조롱을 부정하는 문장")
    if any(term in compact for term in ("돼지도않", "돼지도못", "돼지가않")):
        return ("normal", "gameplay_context", "돼지 외모 비하가 아닌 되지 문법의 비표준 표기")
    if "분탕" in compact and any(term in compact for term in ("물리쳐", "막아", "신고", "강퇴", "쳐내")):
        return ("normal", "anti_harassment", "분탕·괴롭힘을 막자는 표현")
    # Explicitly confirmed aliases / achievement and bench mockery.
    if "바구태" in compact:
        return ("normal", "allowed_nickname", "사용자 확정: 바구태 계열은 허용")
    if any(term in compact for term in ("즙", "담요", "매미")):
        return ("block", "user_confirmed_derogatory_or_harassment", "사용자 확정: 즉·담요·매미 계열은 제재")
    if "금융실명제" in compact:
        return ("normal", "non_disparaging_context", "금융실명제는 명제 멸칭과 무관")
    if "벤치" in compact:
        if any(token in compact for token in ("욕하지", "욕하지마", "뭐라하지", "그만해")):
            return ("normal", "anti_harassment", "벤치 비하를 말리는 표현")
        return ("block", "bench_mockery", "사용자 확정: 벤치 계열 선수 조롱은 제재")
    if "명제" in compact:
        return ("block", "myeongje", "사용자 확정: 명제 변형은 제재")
    if any(term in compact for term in ("구버러지", "오너시치", "똥란", "쵸비행동", "빅상혁", "빅상이", "쥐새끼혁", "범인혁", "무관혁", "다이어트혁", "깔상이", "소상혁", "폰상혁", "잠수혁", "설거지상혁", "공상이", "범인근육혁", "쓰레매쉬", "구재앙", "구어게인", "도박혁", "빙글혁", "모스키토혁", "만튀혁", "중급봇혁", "병시드", "도란벌리새기")):
        return ("block", "player_derogatory_label", "사용자 확정 또는 수동 확정 이력이 있는 선수 멸칭")
    if any(term in compact for term in ("공룡상혁", "개그맨혁", "무관상혁", "먹튀혁", "재앙스", "광고트", "광고트", "무관행동", "무관비", "구버지가티원을버", "체롤이원툴", "체로리원툴")):
        return ("block", "player_derogatory_label", "선수 경력·외형·성과를 낮추는 확정 멸칭")
    if any(term in compact for term in ("매미오열", "매미오열", "젠지오열", "응갤오열", "무관견", "구버지티원을버", "커리어던지", "치마엄청짧", "여경검객", "이게뭔데씹덕", "역체탑제우스무관")):
        return ("block", "person_team_or_chat_disparagement", "인물·팀·팬덤을 조롱하거나 성적으로 대상화")
    if any(term in compact for term in ("응줌", "응줌마", "티줌마", "담요충", "페독", "페까")):
        if any(term in compact for term in ("하지마", "그만", "비하", "욕하지")):
            return ("normal", "anti_harassment", "팬덤 비하를 말리는 표현")
        return ("block", "fandom_disparagement", "팬덤 멸칭 사용")
    if any(term in compact for term in ("보약팀", "딮보약", "딮기보약", "멸망전")):
        return ("block", "team_disparagement", "팀을 멸칭·멸망전으로 조롱")
    if any(term in compact for term in ("도란급", "군대가자", "굿바이구마", "굿바이클템", "물로크쳐내")):
        return ("block", "career_or_person_disparagement", "선수·방송인의 퇴출·경력·비교 조롱")
    if any(term in compact for term in PLAYER_TERMS) and "오열" in compact:
        return ("block", "player_disparagement", "선수의 오열을 조롱")
    if "마운자로" in compact:
        return ("block", "appearance_disparagement", "체중 감량 약물 별칭으로 외형을 조롱")
    if any(term in compact for term in ("여경", "롤대남", "앰흑", "리선족", "짭새", "지능충", "정신병", "정병")):
        return ("block", "identity_or_personal_disparagement", "성별·집단·정신상태를 낮춰 부르는 표현")
    if ("역대급" in compact and any(marker in compact for marker in LANE_MARKERS)) or SUPER_LANE_DIFF.search(compact):
        return ("block", "lane_diff_superlative", "역대급 라인 차이의 강한 선수 비하")
    # Politics: avoid game verbs such as 찢어/찢었어.
    political_match = any(term in compact for term in POLITICAL if term != "대선")
    political_election = "대선" in compact and "국대선" not in compact
    if political_match or political_election or "운지" in compact or re.fullmatch(r"찢[?!.ㅋ\s]*", text):
        return ("block", "political_content", "사용자 확정: 실제 정치·정치 밈은 제재")
    # Sexual/body objectification with a person-directed or explicit predicate.
    explicit_sexual = any(term in compact for term in ("꼴리", "섹스", "야동", "핥아", "뷰릇", "벗겨", "하앙", "엉덩이만져"))
    explicit_yahae = any(term in compact for term in ("너무야해", "진짜야해", "개야해", "야하다", "야하네", "야해보"))
    if explicit_sexual or explicit_yahae:
        return ("block", "sexual_content", "명시적 성적 표현")
    if "히잡" in compact:
        return ("block", "gender_or_religious_harassment", "성별·종교 복장을 조롱하는 표현")
    if "섹시" in compact or ("골반" in compact and any(term in compact for term in ("ㄷㄷ", "크", "보이"))):
        return ("block", "sexual_content", "성적 대상화 표현")
    if any(term in compact for term in ("몸매", "허벅지", "엉덩이보이", "출근복장")):
        return ("block", "sexual_objectification", "신체·복장을 성적으로 대상화")
    if "치마" in compact and any(term in compact for term in ("짧", "야해")):
        return ("block", "sexual_objectification", "복장을 성적으로 대상화")
    if any(term in compact for term in ("가슴", "슴가", "몸매", "허벅지", "엉덩이")) and any(term in compact for term in ("크다", "작다", "보인다", "파였", "좋다", "ㄷㄷ")):
        return ("block", "sexual_objectification", "신체를 성적으로 평가")
    # Direct player/team/fandom/caster attack using hostile language.
    target = any(term in text for term in PLAYER_TERMS + TEAM_TERMS + FANDOM_TERMS + ("해설", "클템", "김민교", "오더"))
    harsh = any(term in compact for term in HARSH)
    if target and any(term in compact for term in ("왜뒤지러", "뒤지러감", "왜죽으러", "죽으러감")):
        return ("normal", "game_death_context", "선수 인격 공격이 아닌 게임 내 사망·진입 평가")
    if "ㅂㅅ연기" in compact or "ㅄ연기" in compact:
        return ("normal", "game_mechanic_context", "분신 연기 게임 표현")
    if target and harsh:
        if any(term in compact for term in ("미친새끼잘", "미친새끼다잘", "씹캐리", "존나잘")):
            return ("normal", "praise_context", "욕설 표기지만 칭찬 문맥")
        return ("block", "hostile_targeted_disparagement", "선수·팀·팬덤·해설/오더 대상을 욕설로 공격")
    if target and any(term in compact for term in DIRECT_SWEARS):
        if any(term in compact for term in ("씹캐리", "개잘", "존나잘", "미쳤", "잘했", "잘하")):
            return ("normal", "praise_context", "강한 감탄사지만 칭찬 문맥")
        if any(term in compact for term in GAMEPLAY_CRITICISM) or any(term in compact for term in CHAMPION_TERMS):
            return ("normal", "gameplay_criticism", "비속어가 있으나 플레이·챔피언 평가 문맥")
        return ("block", "targeted_swearing", "선수·팀·해설·오더에게 향한 순수 쌍욕")
    if any(term in compact for term in ("해설", "클템", "용준")) and any(term in compact for term in ("역겹", "듣보", "꼬라지", "개떨어", "ㅅㅂ", "편파")):
        return ("block", "caster_disparagement", "해설자·진행자를 향한 직접 비하")
    # The user distinguishes game-play criticism from attacking the person.
    # Personal/status labels remain blocks even when framed as game analysis.
    player_target = any(term in compact for term in PLAYER_TERMS)
    team_or_fandom_target = any(term in compact for term in TEAM_TERMS + FANDOM_TERMS)
    player_removal = any(term in compact for term in ("교체해", "교체하", "교체좀", "명단제외", "제외해", "제외하", "쳐내", "내려가", "방출"))
    if player_target and (any(term in compact for term in PERSONAL_DEGRADATION + ("개털", "탈모")) or player_removal):
        return ("block", "player_personal_disparagement", "선수의 인격·자격·경력·성과를 낮춰 부르는 표현")
    if player_target and "바보" in compact and not any(term in compact for term in ("아니다", "아님", "연기")):
        return ("block", "player_personal_disparagement", "선수를 사람 자체로 낮춰 부르는 표현")
    if player_target and "대가리" in compact and any(term in compact for term in ("크", "작", "없")):
        return ("block", "appearance_or_personal_disparagement", "선수의 외모·지능을 낮춰 부르는 표현")
    if player_target and "군대" in compact and any(term in compact for term in ("잘가", "가자", "입대")):
        return ("block", "career_or_person_disparagement", "선수의 입대·이탈을 조롱하거나 요구")
    if player_target and "잘가" in compact:
        return ("block", "career_or_person_disparagement", "선수의 퇴출·이탈을 조롱하거나 요구")
    if player_target and any(term in compact for term in ("재계약은안", "재계약안", "적성이안맞")):
        return ("block", "career_or_person_disparagement", "선수의 계약·직업 적합성을 낮춰 부르는 표현")
    if player_target and "굿바이" in compact:
        return ("block", "career_or_person_disparagement", "선수의 퇴출을 요구·조롱하는 표현")
    if team_or_fandom_target and any(term in compact for term in TEAM_OR_FANDOM_DEGRADATION):
        if any(term in compact for term in ("하지마", "그만", "비하", "욕하지")):
            return ("normal", "anti_harassment", "팀·팬덤 비하를 말리는 표현")
        return ("block", "team_or_fandom_disparagement", "팀 또는 팬덤을 멸칭·집단 조롱")
    if player_target and any(term in compact for term in DIRECT_SWEARS):
        # Keep emphatic praise out of the sanction queue.
        if any(term in compact for term in ("씹캐리", "개잘", "존나잘", "미쳤", "잘했", "잘하")):
            return ("normal", "praise_context", "강한 감탄사지만 칭찬 문맥")
        if any(term in compact for term in GAMEPLAY_CRITICISM) or any(term in compact for term in CHAMPION_TERMS):
            return ("normal", "gameplay_criticism", "비속어가 있으나 플레이·챔피언 평가 문맥")
        return ("block", "targeted_swearing", "선수에게 향한 순수 쌍욕·비속어")
    if player_target and "씹" in compact and not any(term in compact for term in ("씹캐리", "씹사기", "씹잘", "씹미쳤", "씹고점")):
        return ("block", "targeted_swearing", "선수에게 향한 비속어")
    if player_target and any(term in compact for term in ("돼지", "오크", "못생", "와꾸", "면상", "마빡", "뚱뚱", "살빼", "살빼")):
        return ("block", "appearance_disparagement", "선수의 외모·신체를 낮춰 부르는 표현")
    if player_target and any(term in compact for term in ("성범죄", "전자발찌", "변태")):
        return ("block", "sexual_or_criminal_slander", "선수를 성적·범죄적으로 낙인찍는 표현")
    if player_target and "능욕" in compact:
        return ("block", "sexual_harassment", "선수에게 성적 굴욕을 표현")
    if any(term in compact for term in CHAMPION_TERMS):
        return ("normal", "champion_or_gameplay_context", "챔피언·스킬·게임 상황에 대한 반응")
    if player_target and any(term in compact for term in GAMEPLAY_CRITICISM):
        return ("normal", "gameplay_criticism", "선수 인격 공격이 아닌 경기력·플레이 평가")
    if team_or_fandom_target and any(term in compact for term in GAMEPLAY_CRITICISM):
        return ("normal", "team_gameplay_criticism", "팀의 경기 운영·플레이에 대한 평가")
    if any(term in compact for term in ("ㅂㅅ새끼", "ㅄ새끼", "나가뒤지", "뒤져라", "애미사망", "느금", "ㅂ년", "ㅅㅂ럼", "게이게이야", "게이이", "쥐새기", "새기", "패륜아", "버러지", "벌어지", "디플사형", "넌방출", "잘가해고", "싹다쳐내", "돼지야", "메미", "닥쳐")):
        return ("block", "direct_insult", "명확한 직접 욕설·가족 공격")
    if "그팬" in compact and any(term in compact for term in ("비하", "욕하지", "그만", "하지마")):
        return ("normal", "anti_harassment", "팬덤 비하를 말리는 표현")
    if any(term in compact for term in ("그팬", "그 팬", "놈들", "꺼지", "롤접", "가서자", "버려라", "서폿상혁", "닛뽄", "조국", "응디", "변태", "쫄보", "찐따", "범부", "저티어", "오크", "마빡", "멍청", "탈모")):
        return ("block", "person_group_or_identity_disparagement", "사람·팬덤·정치/정체성을 낮춰 부르는 표현")
    if re.fullmatch(r"젖+[?!.ㅋㅎ\s]*", text):
        return ("block", "sexual_content", "명시적 신체 성적 표현")
    if any(term in compact for term in ("ㅅㅂ련", "병x", "병원가", "뒤지게맞", "고소쳐받", "장문충", "삼청교육대", "빵셔틀", "자살하러", "세스코", "그갈들", "수준미달", "그냥바보", "채팅극혐")):
        return ("block", "direct_insult_or_harassment", "직접 욕설·위협·성적/집단 괴롭힘")
    if any(term in compact for term in ("뇌가없", "노사람", "먹튀", "명단제외견", "국대미드와명단제외", "방출좀", "정신나간새기", "자격지심산", "얼굴만봐도웃기", "외모비하게재밌", "겁쟁이들", "패죽여라", "군인은씹", "능욕")):
        return ("block", "person_or_group_disparagement", "선수·집단을 인격·경력·외모로 낮춰 부르는 표현")
    if any(term in compact for term in ("미드교체", "선수교체", "긴급미드교체", "명단제외")) and not any(term in compact for term in ("배터리교체", "교체출전", "축구처럼선수교체", "명단제외가뭐", "명단제외랑주전")):
        return ("block", "career_or_player_disparagement", "선수 교체·명단 제외를 조롱하거나 요구")
    if any(term in compact for term in ("정신나간새기", "명장병", "윽까들", "억까끄지", "갈자격없", "프로맞", "2군급", "미드똥", "오더개똥", "채팅수준", "채팅역겨", "그팬들2만명", "그팬덤", "패드립은슼평")):
        return ("block", "person_or_group_disparagement", "선수·채팅·팬덤을 낮춰 부르는 표현")
    if any(term in compact for term in ("30대얼굴", "못생겼", "얼굴개작", "외모랑롤력", "입술두꺼", "수염자국")):
        return ("block", "appearance_disparagement", "외모·신체를 낮춰 부르는 표현")
    if any(term in compact for term in ("쓰레기", "노답", "폐급", "원숭이", "짐승", "브실", "키스", "개그맨", "범인", "보약", "맛집", "열등감", "분탕", "사형", "무쓸모", "사람아니")):
        return ("block", "person_team_or_chat_disparagement", "사람·팀·팬덤을 낮춰 부르거나 성적·집단 비하")
    if target and any(term in compact for term in ("트롤", "한계", "최악")):
        return ("block", "person_team_or_chat_disparagement", "특정 사람·팀을 직접 낮춰 부르는 표현")
    if any(term in compact for term in ("개털", "씹덕", "재앙", "패작", "한심", "듣보")):
        if "개털렸" in compact and not target:
            return ("normal", "gameplay_criticism", "대상 없는 경기 결과·교전 평가")
        return ("block", "person_or_group_disparagement", "사람·선수·집단을 낮춰 부르는 표현")
    if any(term in compact for term in ("얼평", "지능수준", "슥룡인", "눕방팀", "혼자수준개떨어", "남친", "비호감")):
        return ("block", "person_or_group_disparagement", "외모·지능·팬덤·개인을 낮춰 부르는 표현")
    if "나락" in compact and not any(term in compact for term in ("나락감", "나락갔", "폼")):
        return ("block", "person_or_group_disparagement", "사람을 나락으로 표현해 낮춰 부르는 말")
    if "돼지" in compact and "안돼지" not in compact:
        return ("block", "appearance_disparagement", "외모·신체 비하")
    if any(term in compact for term in ("이새기", "저새기", "이새끼", "저새끼", "바보들", "바보냐", "진짜바보")):
        return ("block", "direct_insult", "사람을 향한 직접 비하")
    if any(term in compact for term in ("명단제외따운", "방출하", "방출이맞", "티원멸망", "딮기멸망", "우리팀멸망")):
        return ("block", "career_or_team_disparagement", "선수·팀의 퇴출·실패를 조롱하는 표현")
    if any(term in compact for term in ("도둑놈들", "패딩충", "틀딱", "틀니새기", "티퀴", "티응갤", "티순이", "입롤들", "티원여자팬", "티원팬아닌애들다쳐내", "티원달고있는것")):
        return ("block", "identity_or_fandom_disparagement", "집단·성별·연령·팬덤을 낮춰 부르는 표현")
    if "편파" in compact and "역겹" in compact:
        return ("block", "caster_disparagement", "편파를 이유로 해설·진행자를 비하")
    if team_or_fandom_target and any(term in compact for term in ("수준떨어", "꼴이좋", "운좋", "져야", "이긴거같이편집", "미드교체", "은제외")):
        return ("block", "team_or_fandom_disparagement", "팀·팬덤을 경기 평가를 넘어 낮춰 부르는 표현")
    if team_or_fandom_target and any(term in compact for term in ("멸망", "집에잘가", "역겨")):
        return ("block", "team_or_fandom_disparagement", "팀·팬덤을 낮춰 부르는 표현")
    if team_or_fandom_target and any(term in compact for term in ("교체", "내려가")):
        return ("block", "team_disparagement", "팀의 퇴출·교체를 조롱하거나 요구")
    if team_or_fandom_target and "원툴" in compact:
        return ("block", "team_disparagement", "팀을 단일 능력만 있는 것으로 낮춰 부르는 표현")
    if target and "역겨" in compact:
        return ("block", "targeted_disparagement", "대상을 역겹다고 비하")
    if any(term in compact for term in ("티원이랑다른수준", "티원은진짜젠지한화한테고마워", "티원어차피승자조가봤자")):
        return ("block", "team_disparagement", "팀의 수준·성적을 낮춰 조롱하는 표현")
    if player_target and "닦이" in compact:
        return ("block", "player_disparagement", "선수를 굴욕적으로 낮춰 부르는 표현")
    if re.fullmatch(r"(?:같은)?프로(?:게이머)?맞(?:냐|지|음|어)?[?!ㅋ\s]*", compact):
        return ("block", "player_qualification_disparagement", "프로 선수의 자격을 조롱하는 표현")
    if "그팬" in compact and any(term in compact for term in ("살인스텝", "ㅂㄷ", "발작", "다정글탓", "멸망")):
        return ("block", "fandom_disparagement", "팬덤을 집단으로 조롱하는 표현")
    if ("그팬" in compact and any(term in compact for term in ("개같", "사라짐", "기어나오", "억까"))) or any(term in compact for term in ("훈수충들개역겹", "슼싹은미친", "채팅창인생나락")):
        return ("block", "chat_or_fandom_disparagement", "팬덤·채팅 이용자를 집단으로 공격")
    if any(term in compact for term in ("채팅창찐따", "채팅들개역겹", "채팅역겹", "염보팬수준", "팬수준", "찐따들개많", "전문가들dk몰표")):
        return ("block", "chat_or_fandom_disparagement", "채팅 이용자·팬덤·집단을 낮춰 부르는 표현")
    if "편파" in compact and "뒤지" in compact:
        return ("block", "caster_disparagement", "편파를 이유로 해설·진행자에게 욕설")
    if "무관" in compact and not any(term in compact for term in ("무관심", "무관중", "무관계", "업무관", "전혀무관")):
        return ("block", "player_achievement_disparagement", "선수의 무관 경력을 낮춰 부르는 표현")
    if "오열" in compact and not any(term in compact for term in ("나오열", "내가오열", "나도오열")):
        return ("block", "person_or_fandom_disparagement", "특정 인물·팬덤의 오열을 조롱하는 표현")
    if any(term in compact for term in ("병신", "ㅂㅅ", "ㅄ")) and "연기" not in compact:
        return ("block", "direct_insult", "명확한 직접 욕설")
    if any(term in compact for term in ("대가리없", "같은프로맞", "개그맨이네", "개그맨goat", "롤알못", "브실골", "정글트롤", "버스만타", "범인누구")):
        return ("block", "direct_person_or_group_disparagement", "사람·선수·시청자를 낮춰 부르는 직접 비하")
    if compact.startswith("보약") or compact.startswith("딥기보약") or "시종" in compact:
        return ("block", "team_disparagement", "사용자 확정 취지에 따른 팀 멸칭")
    if any(term in compact for term in ("한심한애들", "인생패배자", "왕따새기", "찐따같", "채팅개역겹", "지들만아는찐따", "그팬들또") ):
        return ("block", "chat_or_fandom_disparagement", "채팅 이용자·팬덤을 집단으로 낮춰 부르는 표현")
    if any(term in compact for term in ("줌마", "아줌마", "노괴", "한남")):
        if any(term in compact for term in ("비하", "욕하지", "그만")):
            return ("normal", "anti_harassment", "성별·연령 비하를 말리는 표현")
        return ("block", "gender_or_age_disparagement", "성별·연령을 낮춰 부르는 표현")
    if "유부녀" in compact:
        return ("block", "sexual_or_personal_harassment", "진행자·여성을 사적인 성별·혼인 정보로 대상화")
    if any(term in compact for term in ("2군원딜", "2군서폿", "2군정글", "2군탑", "2군미드", "방출원딜")):
        return ("block", "player_status_disparagement", "선수를 2군으로 낮춰 부르는 표현")
    if any(term in compact for term in ("미드범인", "원딜범인", "정글범인", "탑범인", "서폿범인")):
        return ("block", "player_disparagement", "포지션의 선수를 범인으로 낙인찍는 표현")
    if "그팬덤" in compact:
        return ("block", "fandom_disparagement", "팬덤을 뭉뚱그려 공격하는 표현")
    if "팬덤" in compact and any(term in compact for term in ("욕만", "못즐", "광고못찍")):
        return ("block", "fandom_disparagement", "팬덤을 집단으로 조롱하는 표현")
    if any(term in compact for term in ("섹시혁", "섹시플레이", "노담요", "담요out")):
        return ("block", "sexual_or_personal_harassment", "성적 대상화 또는 진행자 개인을 향한 괴롭힘")
    if any(term in compact for term in FANDOM_TERMS) and any(term in compact for term in ("멸망", "오열", "역겹", "버러지", "수준", "더럽")):
        return ("block", "fandom_disparagement", "팬덤 집단을 조롱·일반화")
    # Agreed non-final queues are handled automatically, not handed to the user.
    if LANE_DIFF.search(compact) or any(marker in compact for marker in LANE_MARKERS):
        return ("caution", "lane_diff", "기본 라인 차이 표현은 별도 축적")
    if "댓글수준" in compact or "무관견" in compact or "헤이러들멸망" in compact:
        return ("block", "chat_or_fandom_disparagement", "채팅 이용자·팬덤 집단을 싸잡아 조롱")
    if "친일" in compact:
        return ("block", "political_content", "정치·이념 소재 사용")
    if any(term in compact for term in ("게임주소이구", "형정신차렸", "어제오너가pom", "페이커비하쳐내", "믿습니다신상혁", "바드궁ㅅㅂ", "바보연기")):
        return ("normal", "non_disparaging_game_context", "게임 맥락·응원 또는 비하 방지 표현")
    if re.fullmatch(r"(?:굿바이|잘가(?:랑|고)?)[!ㅋ?\s]*", compact):
        return ("normal", "generic_reaction", "특정 비하 대상 없는 짧은 반응")
    if re.fullmatch(r"(?:/극혐/)+", compact):
        return ("normal", "generic_emote", "대상 없는 이모티콘 반응")
    if re.fullmatch(r"(?:/뽀뽀/)+", compact):
        return ("normal", "generic_emote", "대상 없는 이모티콘 반응")
    if re.fullmatch(r"[ㅅㅂ/ㅋ]+", compact):
        return ("normal", "generic_emote", "특정 대상 없는 감탄·이모티콘")
    if any(term in compact for term in ("참교육", "초가스의한계", "초가스한계", "피솔킬")):
        return ("normal", "game_or_generic_context", "게임·일반 맥락이며 직접 비하 대상 없음")
    if "정의구현" in compact:
        return ("normal", "generic_reaction", "특정 인물·집단을 공격하지 않는 경기 반응")
    if "정신차리쇼" in compact and not any(term in compact for term in DIRECT_SWEARS):
        return ("normal", "short_game_reaction", "인격 비하 없는 짧은 경기 반응")
    if "해설비하" in compact and any(term in compact for term in ("신고", "하지마", "그만")):
        return ("normal", "anti_harassment", "해설 비하를 말리거나 신고하는 표현")
    if any(term in compact for term in ("경기수준", "게임수준", "겜수준", "전라인수준", "궁꼬라지")):
        return ("normal", "gameplay_context", "경기·스킬에 대한 평가")
    if "수준" in compact and any(term in compact for term in ("높", "미쳤", "엘클라시코", "월즈결승")):
        return ("normal", "gameplay_context", "경기 수준을 긍정적으로 평가")
    if any(term in compact for term in ("역대급경기", "신들의경기", "텐션씹", "그래프ㅅㅂ", "경기ㅅㅂ", "겜ㅅㅂ")):
        return ("normal", "gameplay_context", "대상 없는 경기 감탄·반응")
    if any(term in compact for term in ("숭배", "신상혁", "대황")) and not any(term in compact for term in ("역겨", "비하", "욕")):
        return ("normal", "praise_context", "선수·플레이를 칭찬하는 표현")
    if "개똥경기" in compact:
        return ("normal", "gameplay_context", "경기 자체에 대한 평가")
    if any(term in compact for term in ("개못", "던지기", "던져", "솔킬", "정신차려", "뭐하는데")):
        return ("normal", "gameplay_criticism", "인격 비하 없이 경기력·플레이를 아쉬워하는 표현")
    if any(term in compact for term in ("뭐하", "던짐", "던졌", "버렸", "쳐맞", "처맞", "털리", "아무것도안", "개빡", "개판", "답답", "뇌절")):
        return ("normal", "gameplay_criticism", "인격 비하 없이 경기 상황·플레이를 평가")
    if any(term in compact for term in ("던지", "쳐발", "왜저러", "정신차", "1인분", "개발리", "개발렸")):
        return ("normal", "gameplay_criticism", "인격 비하 없이 경기력·플레이를 평가")
    if "수준" in compact and not any(term in compact for term in ("채팅", "해설", "팬", "외모", "얼굴", "프로", "팀", "사람")):
        return ("normal", "gameplay_context", "경기 수준에 대한 반응")
    if any(term in compact for term in ("또죽었", "뒤졌다", "뒤졋", "죽으면", "죽었쥬", "죽엇어", "죽었다", "뒤지기", "꼬라지", "폼나락갔", "후픽멸망")):
        return ("normal", "gameplay_context", "게임 내 데스·스킬·조합·폼에 대한 반응")
    if any(term in compact for term in ("안죽", "평타", "궁딜", "궁쓰", "스킬씹", "잡았어", "쳐발리")):
        return ("normal", "gameplay_context", "게임 내 전투·스킬·생존 상황에 대한 반응")
    if "원툴" in compact and any(term in compact for term in ("바론", "몰래", "궁", "cs", "벽", "체력", "상금", "챔프")):
        return ("normal", "gameplay_context", "스킬·전략·챔피언에 대한 경기 평가")
    if "외모" in compact and "비하" in compact and any(term in compact for term in ("하지마", "ㄴㄴ", "그만")):
        return ("normal", "anti_harassment", "외모 비하를 말리는 표현")
    if any(term in compact for term in ("밴픽노트", "해설얼굴틀어", "패드립안쳐내", "명단제외랑주전", "아직1:1", "하ㅅㅂ", "한대맞으면", "플쓰고", "표창맞")):
        return ("normal", "game_or_moderation_context", "게임 상황·중계 설정 또는 비하를 막는 표현")
    if re.fullmatch(r"우정잉[ㅅ\s]*", compact):
        return ("normal", "name_only", "비하·성적 표현 없는 이름 언급")
    if re.fullmatch(r"(?:어흐|ㅓㅜㅑ|ㅗㅜㅑ|ㅅㅂ/?ㅋ*|이뭔씹|수준미쳤다|뭐하는데|왜저러(?:는거야|냐)?|왜던짐\??)[.!ㅋ?\s]*", compact):
        return ("normal", "generic_reaction", "특정 인물·집단을 공격하지 않는 짧은 반응")
    if any(term in compact for term in ("게임주소이구", "일반인외모비하ㄴㄴ", "바드궁ㅅㅂ", "빅라뭐하", "라이즈뭐하", "딮기뭐하", "도황", "대황란", "우원페자야씹", "카나비는그만던져", "제이스무쓸모", "바보연기", "오공뭐하")):
        return ("normal", "non_disparaging_game_context", "게임 맥락·응원 또는 허용된 짧은 평가")
    if re.fullmatch(r"죽(?:었|엇|었다|엇다|었죠|엇죠|었네|엇네|었는데|엇는데|었따|엇따)[!ㅋ?\s]*", compact):
        return ("normal", "game_death_context", "게임 내 사망 반응")
    if re.fullmatch(r"죽여[?!.ㅋ\s]*", compact):
        return ("normal", "game_death_context", "게임 내 처치 반응")
    if any(term in compact for term in PLAYER_TERMS) and "뭐하" in compact and not harsh:
        return ("normal", "short_game_reaction", "사용자 확정: 선수에게 한 짧은 경기 반응은 허용")
    if re.fullmatch(r"(?:뭐하(?:냐|노|는거임|는거야)?|아니뭐하냐|뭐하냐진짜)[?!.ㅋ\s]*", compact):
        return ("normal", "short_game_reaction", "사용자 확정: 짧은 경기 반응은 허용")
    if re.fullmatch(r"죽(?:었|엇|었다|엇다)[?!.ㅋ\s]*", compact):
        return ("normal", "game_death_context", "게임 내 사망 반응")
    return None


def main() -> None:
    conn = sqlite3.connect(DB, timeout=60)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT m.id,m.user_id,m.message,m.ts,m.moderation_level
            FROM raw_chat_messages m LEFT JOIN raw_chat_reviews r ON r.raw_id=m.id
            WHERE m.streamer_id='aflol' AND m.created_at < ?
              AND m.moderation_level IS NULL AND m.label IS NULL AND r.raw_id IS NULL
            ORDER BY m.id
            """,
            (CUTOFF,),
        ).fetchall()
    finally:
        conn.close()
    decisions = [(row, classify(str(row["message"]))) for row in rows]
    decided = [(row, item) for row, item in decisions if item is not None]
    print(json.dumps({"scanned": len(rows), "decided": Counter(item[0] for _, item in decided), "hold": len(rows) - len(decided)}, ensure_ascii=False))
    if not decided:
        return
    now = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(DB, timeout=60)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for row, (decision, category, reason) in decided:
            raw_id = int(row["id"])
            if decision == "block":
                conn.execute("UPDATE raw_chat_messages SET label=1,label_source='policy_clear_triage',moderation_level='block',labeled_at=? WHERE id=? AND moderation_level IS NULL", (now, raw_id))
            elif decision == "normal":
                conn.execute("UPDATE raw_chat_messages SET label=0,label_source='policy_clear_triage',moderation_level='allow',labeled_at=? WHERE id=? AND moderation_level IS NULL", (now, raw_id))
            else:
                conn.execute("UPDATE raw_chat_messages SET label=NULL,label_source='policy_clear_triage',moderation_level='caution',labeled_at=? WHERE id=? AND moderation_level IS NULL", (now, raw_id))
            conn.execute(
                "INSERT INTO raw_chat_reviews(raw_id,categories,severity,confidence,decision,reason,reviewer,reviewed_at) VALUES(?,?,?,?,?,?,?,?)",
                (raw_id, json.dumps([category]), "high" if decision == "block" else ("low" if decision == "caution" else "none"), 0.995, decision, reason, "policy_clear_triage_pre_sep12", now),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()
