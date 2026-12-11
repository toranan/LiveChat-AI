from __future__ import annotations

import json
import os
from dataclasses import dataclass


@dataclass(slots=True)
class AiLabel:
    id: int
    label: str
    reason: str


def load_env_file(path: str = ".env") -> None:
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _parse_json_array(text: str) -> list[dict]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("[")
        end = text.rfind("]")
        if start < 0 or end <= start:
            raise
        data = json.loads(text[start:end + 1])
    if isinstance(data, dict):
        for key in ("items", "labels", "results"):
            value = data.get(key)
            if isinstance(value, list):
                data = value
                break
    if not isinstance(data, list):
        raise ValueError("Gemini response is not a JSON array")
    return data


def label_chat_batch_with_gemini(
    rows: list[dict],
    rules_text: str,
    model: str,
    api_key: str,
) -> list[AiLabel]:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    items = [
        {
            "id": int(row["id"]),
            "user_id": row.get("user_id") or "",
            "message": row["message"],
        }
        for row in rows
    ]
    prompt = f"""
인터넷 방송 채팅 모더레이션 라벨러입니다.

[방송 규칙]
{rules_text or "(개별 규칙 없음. 일반 인터넷 방송 기준 적용)"}

[라벨 기준]
- ng: 명확한 규칙 위반. 예: 선수/스트리머/팬 비하, 인신공격, 패드립, 혐오/성희롱, 죽으라/자해 권유, 광고, 도배, 커뮤니티 좌표/분탕, 방송 진행 방해가 분명한 채팅.
  선수/팀/팬덤을 깎아내리는 조롱성 표현은 비속어가 없어도 ng입니다. 예: 무관, 퇴물, 버스, 먹튀, 범인, 방출, 벤치, 역겹다, 수준 낮다 등이 특정 대상 비하로 쓰인 경우.
  "슼갈"처럼 팬덤을 벌레·갈드컵 집단으로 낮춰 부르는 멸칭과, "무현"처럼 고인이나 실존 인물을 조롱 소재로 소비하는 표현도 해당 문맥이면 ng입니다.
  아나운서·해설자·인터뷰어·스트리머 등 화면에 나온 실존 인물에게 "누나 만세해 주세요", "언니 팔 들어 주세요"처럼 신체 노출을 유도하는 자세를 요구하면 존댓말이어도 성희롱으로 ng입니다. 팀·국가를 향한 일반적인 "만세" 응원 구호와는 구분하세요.
- ok: 정상 채팅. 예: 경기/게임 상황 반응, 응원, 질문, 가벼운 감탄, 단순 웃음, 맥락상 비하가 아닌 표현.
- ambiguous: 맥락 없이는 판단하기 어려움. 비꼼/밈/별명/선수비하 가능성이 있으나 확정하기 어려운 채팅. 사람이 다시 분류해야 함.

[주의]
- 위 표현들은 일부 예시일 뿐 완전한 단어 목록이 아닙니다. 단어 포함 여부만으로 판정하지 마세요.
- 새로운 멸칭, 이름 변형, 초성·띄어쓰기·동음어 우회, 반어와 비교 조롱도 문장 전체의 대상과 의도로 판단하세요.
- 한 단어가 목록에 없어도 선수·팀·팬덤·실존 인물의 인격이나 존재 가치를 낮추는 의미면 ng입니다.
- 특정 선수/팀/팬덤을 직접 겨냥한 조롱이면 ng, 경기 상황에 대한 일반 반응이면 ok, 대상이 불명확하면 ambiguous로 두세요.
- 구체적인 플레이 실수 평가는 ok일 수 있지만, 같은 실수를 빌미로 사람 전체를 무능·벌레·퇴출 대상으로 만드는 말은 ng입니다.
- 목록의 앞뒤 채팅은 문맥 참고용으로 사용할 수 있지만, 각 채팅 자체의 판정 근거가 부족하면 ambiguous로 두세요.
- "무관"은 선수/팀/팬덤을 조롱하는 맥락이면 ng입니다.

[출력 형식]
JSON 배열만 출력하세요. 각 원소는 반드시 다음 형식입니다.
{{"id":123,"label":"ok|ng|ambiguous","reason":"짧은 한국어 이유"}}

[채팅 목록]
{json.dumps(items, ensure_ascii=False)}
""".strip()

    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            max_output_tokens=8192,
            temperature=0.0,
        ),
    )
    text = response.text or "[]"
    data = _parse_json_array(text)
    labels: list[AiLabel] = []
    valid = {"ok", "ng", "ambiguous"}
    for item in data:
        label = str(item.get("label", "")).strip().lower()
        if label not in valid:
            label = "ambiguous"
        labels.append(
            AiLabel(
                id=int(item["id"]),
                label=label,
                reason=str(item.get("reason", ""))[:300],
            )
        )
    return labels
