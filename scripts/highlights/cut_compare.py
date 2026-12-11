"""Compare two ways to cut a funny moment: (A) flood onset - 15s rule, (B) Gemini watches video+audio with chat hints.

usage: cut_compare.py SCRATCH_DIR MODEL
"""
import json
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urljoin

from google import genai
from google.genai import types

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36")
REF = "https://vod.sooplive.co.kr/"
LAUGH = ("ㅋㅋ", "ㅎㅎ", "웃기", "웃겨", "개웃", "레전드", "ㅁㅊ", "미쳤")
FUNNY_RE = re.compile(r"웃(기|겨|김|겼|겻|참)|레전드|ㄹㅈㄷ")

# (label, title_no, chat onset sec, chat fade sec) from reaction_span.py
MOMENTS = [
    ("#1", "214675441", 1310, 1375),
    ("#2", "214675441", 6445, 6480),
    ("#3", "214675441", 7330, 7415),
]
PRE, POST = 90, 15  # video window given to the model around the chat reaction


def is_laugh(m):
    return any(w in m for w in LAUGH) or (m.count("ㅋ") + m.count("ㅎ")) >= 2


def fmt(s):
    s = int(round(s))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def mmss(s):
    s = int(round(s))
    return f"{s // 60:02d}:{s % 60:02d}"


def parse_mmss(text):
    parts = [float(p) for p in str(text).strip().split(":")]
    sec = 0.0
    for p in parts:
        sec = sec * 60 + p
    return sec


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": REF})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", errors="replace")


def lowest_variant(master_url):
    lines = [l.strip() for l in fetch(master_url).splitlines() if l.strip()]
    best = None
    for i, l in enumerate(lines):
        if l.startswith("#EXT-X-STREAM-INF"):
            bw = int(re.search(r"BANDWIDTH=(\d+)", l).group(1))
            if best is None or bw < best[0]:
                best = (bw, urljoin(master_url, lines[i + 1]))
    return best[1] if best else master_url


def chat_timeline(msgs, w0, w1):
    rows = []
    for b in range(int(w0), int(w1), 5):
        win = [m.strip() for t, m in msgs if b <= t < b + 5]
        if not win:
            continue
        laughs = sum(is_laugh(m) for m in win)
        funny = [m[:25] for m in win if FUNNY_RE.search(m)][:3]
        other = [m[:25] for m in win if not is_laugh(m)][:4]
        rows.append(f"{mmss(b - w0)}  채팅 {len(win)}개 (ㅋㅋ류 {laughs})"
                    + (f"  웃기네/레전드: {' / '.join(funny)}" if funny else "")
                    + (f"  기타: {' / '.join(other)}" if other else ""))
    return "\n".join(rows)


PROMPT = """너는 스트리머 방송의 '웃긴 장면'을 숏폼으로 끊는 편집자다.
첨부 영상은 SOOP 스트리머 김민교 방송 다시보기 중 {dur}초 구간이다(영상 시작 = 00:00).
시청자 채팅이 이 구간에서 크게 웃었다. 아래는 5초 단위 채팅 흐름이다(영상 기준 시간).
채팅은 실제 장면보다 보통 3~10초 늦게 반응한다. 채팅 속 단서 단어가 무엇에 웃었는지 알려준다.

[채팅 흐름]
{timeline}

[끊는 기준]
1. 시작: 웃긴 상황을 이해하는 데 필요한 최소한의 앞 맥락(질문, 상황 설명, 행동이 시작되는 지점)부터. 말하는 문장 중간에서 시작하지 말 것.
2. 끝: 웃긴 순간 뒤 스트리머/출연자의 반응까지 포함하고, 다음 화제로 넘어가기 전에 끝낼 것. 문장 중간에서 끝내지 말 것.
3. 길이: 20~60초 권장. 맥락이 꼭 필요하면 최대 90초.
4. 채팅 단서가 가리키는 대상을 영상/소리에서 직접 찾아 그 장면이 들어가게 할 것.

JSON으로만 답하라:
{{"what_happened": "무슨 일이 있었고 왜 웃긴지 한두 문장",
  "funny_type": "말|표정·캠|게임화면|상황|복합 중 하나",
  "punchline": "mm:ss (가장 웃긴 순간)",
  "start": "mm:ss",
  "end": "mm:ss",
  "start_reason": "왜 여기서 시작하는지",
  "end_reason": "왜 여기서 끝내는지",
  "title": "숏폼 제목 한 줄"}}"""


def main(sp: Path, model: str):
    client = genai.Client()
    clips_dir = sp / "clips"
    clips_dir.mkdir(exist_ok=True)
    out = []
    for label, title_no, onset, fade in MOMENTS:
        view = json.loads((sp / f"view_{title_no}.json").read_text())["data"]
        f = view["files"][0]
        msgs = [(t, m) for t, u, m in json.loads((sp / "chat_cache" / f"{f['file_info_key']}.json").read_text())]
        w0, w1 = onset - PRE, fade + POST
        clip = clips_dir / f"{title_no}_{w0}_{w1}.mp4"
        if not clip.exists():
            variant = lowest_variant(f["file"])
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                            "-user_agent", UA, "-headers", f"Referer: {REF}\r\n",
                            "-ss", str(w0), "-i", variant, "-t", str(w1 - w0),
                            "-c", "copy", str(clip)], check=True)
        print(f"{label} clip {clip.name} {clip.stat().st_size / 1e6:.1f}MB", flush=True)

        up = client.files.upload(file=str(clip))
        while up.state and up.state.name == "PROCESSING":
            time.sleep(3)
            up = client.files.get(name=up.name)
        prompt = PROMPT.format(dur=w1 - w0, timeline=chat_timeline(msgs, w0, w1))
        resp = client.models.generate_content(
            model=model, contents=[up, prompt],
            config=types.GenerateContentConfig(response_mime_type="application/json"))
        r = json.loads(resp.text)
        usage = resp.usage_metadata
        b_start, b_end = w0 + parse_mmss(r["start"]), w0 + parse_mmss(r["end"])
        a_start, a_end = onset - 15, fade
        out.append({"label": label, "title_no": title_no, "window": [w0, w1],
                    "A": [a_start, a_end], "B": [b_start, b_end],
                    "punchline": w0 + parse_mmss(r["punchline"]), "gemini": r,
                    "tokens_in": usage.prompt_token_count, "tokens_out": usage.candidates_token_count})
        client.files.delete(name=up.name)

    (sp / "cut_compare.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    for o in out:
        r = o["gemini"]
        print(f"\n{o['label']}  [{o['title_no']}]   tokens in={o['tokens_in']} out={o['tokens_out']}")
        print(f"  A (onset-15s): {fmt(o['A'][0])} ~ {fmt(o['A'][1])}  ({o['A'][1] - o['A'][0]:.0f}s)")
        print(f"  B (Gemini)   : {fmt(o['B'][0])} ~ {fmt(o['B'][1])}  ({o['B'][1] - o['B'][0]:.0f}s)  punchline {fmt(o['punchline'])}  type={r['funny_type']}")
        print(f"  what: {r['what_happened']}")
        print(f"  start: {r['start_reason']}")
        print(f"  end  : {r['end_reason']}")
        print(f"  title: {r['title']}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
