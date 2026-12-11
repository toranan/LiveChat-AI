"""Regenerate short titles in the user's style: two short lines, '써니 누나 까꿍 / 앵콜 보는 김민교 ㅋㅋㅋㅋ'.

usage (project root, .env sourced): .venv/bin/python retitle.py SCRATCH_DIR
"""
import json
import sys
from pathlib import Path

import anthropic

MODEL = "claude-opus-5-5"
SCHEMA = {
    "type": "object",
    "properties": {
        "best": {"type": "object", "properties": {"line1": {"type": "string"}, "line2": {"type": "string"}},
                 "required": ["line1", "line2"], "additionalProperties": False},
        "alternatives": {"type": "array", "items": {
            "type": "object", "properties": {"line1": {"type": "string"}, "line2": {"type": "string"}},
            "required": ["line1", "line2"], "additionalProperties": False}},
    },
    "required": ["best", "alternatives"],
    "additionalProperties": False,
}

PROMPT = """SOOP 스트리머 김민교 방송 숏폼 제목을 지어라.

[원하는 제목 스타일 - 채널 운영자가 확정한 예시]
예시 A
1줄: 0:3에서 한 골 넣고 이 악물고 팔돌하는 공방 아재
2줄: 팔돌 보고 터진 김민교 ㅋㅋㅋㅋ
예시 B
1줄: 써니 누나 까꿍
2줄: 앵콜 보는 김민교 ㅋㅋㅋㅋ

- 1줄(흰색): 무슨 일이 있었는지 '흐름'이 이어지는 한 문장(원인 → 행동). 장면·채팅에서 실제로 쓰인 고유 단어(인물 이름, 밈 단어)를 살린다. 키워드만 끊어 나열하지 말 것.
- 2줄(노란색): 그걸 보고 김민교가 보인 반응 + ㅋㅋㅋㅋ (예: 'OO 보고 터진 김민교 ㅋㅋㅋㅋ', 'OO 보는 김민교 ㅋㅋㅋㅋ').
- 설명조·과장 낚시 금지. 실제 장면 내용과 맞을 것.
- best 1개와 대안 2개.

[장면 설명]
{what}

[이 장면 자막]
{subs}

[채팅에서 웃긴 포인트로 나온 말]
{chat}"""


def main(sp: Path):
    client = anthropic.Anthropic()
    cuts = json.loads((sp / "cut_compare_claude.json").read_text())
    out = {}
    for c in cuts:
        n = c["label"][1:]
        cues = json.loads((sp / f"subs_v2_{n}" / "cues.json").read_text())
        subs = " / ".join(q["fixed"] for q in cues if q["fixed"])
        sys.path.insert(0, str(sp))
        import add_subtitles as ad
        chat = ad.chat_hints(sp, c["title_no"], c["B"][0], c["B"][1])[:1500]
        resp = client.messages.create(
            model=MODEL, max_tokens=4000,
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{"role": "user", "content": PROMPT.format(what=c["claude"]["what_happened"], subs=subs, chat=chat)}],
        )
        r = json.loads(next(b.text for b in resp.content if b.type == "text"))
        out[n] = r
        print(f"#{n}  (이전: {c['claude']['title']})")
        print(f"   best : {r['best']['line1']} / {r['best']['line2']}")
        for a in r["alternatives"]:
            print(f"   alt  : {a['line1']} / {a['line2']}")
    (sp / "titles_v3.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
