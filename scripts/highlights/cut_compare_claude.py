"""Compare two ways to cut a funny moment:
(A) chat flood onset - 15s  ->  chat fade
(B) Claude looks at frames (every 2s) + whisperx transcript + chat timeline and picks start/end.

usage (from project root, .env sourced):
  .venv/bin/python cut_compare_claude.py SCRATCH_DIR
"""
import base64
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urljoin

import anthropic

MODEL = "claude-opus-5-5"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36")
REF = "https://vod.sooplive.co.kr/"
LAUGH = ("ㅋㅋ", "ㅎㅎ", "웃기", "웃겨", "개웃", "레전드", "ㅁㅊ", "미쳤")
FUNNY_RE = re.compile(r"웃(기|겨|김|겼|겻|참)|레전드|ㄹㅈㄷ")
WHISPER_PY = "/Users/anseung-won/AIStreamerShort/.venv-whisperx/bin/python"
PROJECT = "/Users/anseung-won/AIStreamerShort"

# (label, title_no, chat onset sec, chat fade sec) from reaction_span.py
MOMENTS = [
    ("#1", "214675441", 1310, 1375),
    ("#2", "214675441", 6445, 6480),
    ("#3", "214675441", 7330, 7415),
]
PRE, POST = 90, 15
FRAME_EVERY = 2

SCHEMA = {
    "type": "object",
    "properties": {
        "what_happened": {"type": "string"},
        "funny_type": {"type": "string", "enum": ["말", "표정·캠", "게임화면", "상황", "복합"]},
        "punchline_mmss": {"type": "string", "description": "가장 웃긴 순간의 시각. 구간 기준 mm:ss 형식만 (예: 01:23)"},
        "start_mmss": {"type": "string", "description": "클립 시작 시각. 구간 기준 mm:ss 형식만 (예: 00:45)"},
        "end_mmss": {"type": "string", "description": "클립 끝 시각. 구간 기준 mm:ss 형식만 (예: 01:40)"},
        "start_reason": {"type": "string"},
        "end_reason": {"type": "string"},
        "title": {"type": "string"},
    },
    "required": ["what_happened", "funny_type", "punchline_mmss", "start_mmss", "end_mmss",
                 "start_reason", "end_reason", "title"],
    "additionalProperties": False,
}

INSTRUCTIONS = """너는 스트리머 방송의 '웃긴 장면'을 숏폼으로 끊는 편집자다.
자료는 SOOP 스트리머 김민교 방송 다시보기 중 {dur}초 구간이다(구간 시작 = 00:00).
- 장면 사진: {every}초 간격, 각 사진 앞에 [mm:ss] 표시
- 음성 자막: whisper 자동 자막(오인식 있을 수 있음)
- 채팅 흐름: 5초 단위. 채팅은 실제 장면보다 보통 3~10초 늦게 반응한다. 채팅 속 단서 단어가 무엇에 웃었는지 알려준다.

[끊는 기준]
1. 시작: 웃긴 상황을 이해하는 데 필요한 최소한의 앞 맥락(질문, 상황 설명, 행동이 시작되는 지점)부터. 말하는 문장 중간에서 시작하지 말 것.
2. 끝: 웃긴 순간 뒤 스트리머/출연자의 반응까지 포함하고, 다음 화제로 넘어가기 전에 끝낼 것. 문장 중간에서 끝내지 말 것.
3. 길이: 20~60초 권장. 맥락이 꼭 필요하면 최대 90초.
4. 채팅 단서가 가리키는 대상을 사진/자막에서 직접 찾아 그 장면이 들어가게 할 것.
시간은 모두 구간 기준 mm:ss로 답하라."""


def is_laugh(m):
    return any(w in m for w in LAUGH) or (m.count("ㅋ") + m.count("ㅎ")) >= 2


def fmt(s):
    s = int(round(s))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def mmss(s):
    s = int(round(s))
    return f"{s // 60:02d}:{s % 60:02d}"


def parse_mmss(text):
    m = re.search(r"\d+:\d{2}(?::\d{2})?", str(text))
    if not m:
        raise ValueError(f"no mm:ss in {text!r}")
    sec = 0.0
    for p in m.group(0).split(":"):
        sec = sec * 60 + float(p)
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


def srt_to_lines(srt_path: Path):
    out = []
    for block in srt_path.read_text(encoding="utf-8").strip().split("\n\n"):
        parts = block.strip().splitlines()
        if len(parts) < 3:
            continue
        m = re.match(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)", parts[1])
        if not m:
            continue
        h, mi, s, ms, h2, mi2, s2, ms2 = map(int, m.groups())
        a = h * 3600 + mi * 60 + s + ms / 1000
        b = h2 * 3600 + mi2 * 60 + s2 + ms2 / 1000
        out.append(f"{mmss(a)}-{mmss(b)}  {' '.join(parts[2:])}")
    return "\n".join(out)


def prepare(sp: Path, title_no: str, w0: int, w1: int, file_info: dict):
    work = sp / "clips" / f"{title_no}_{w0}_{w1}"
    work.mkdir(parents=True, exist_ok=True)
    clip = sp / "clips" / f"{title_no}_{w0}_{w1}.mp4"
    if not clip.exists():
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                        "-user_agent", UA, "-headers", f"Referer: {REF}\r\n",
                        "-ss", str(w0), "-i", lowest_variant(file_info["file"]),
                        "-t", str(w1 - w0), "-c", "copy", str(clip)], check=True)
    frames = sorted(work.glob("f_*.jpg"))
    if not frames:
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(clip),
                        "-vf", f"fps=1/{FRAME_EVERY},scale=480:-2", "-q:v", "5",
                        str(work / "f_%03d.jpg")], check=True)
        frames = sorted(work.glob("f_*.jpg"))
    srt = work / "transcript.srt"
    if not srt.exists():
        subprocess.run([WHISPER_PY, "-m", "chat_cut.whisperx_worker", "--input", str(clip),
                        "--output", str(srt), "--model", "large-v3-turbo", "--language", "ko"],
                       check=True, cwd=PROJECT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return clip, frames, srt


def ask_claude(client, frames, transcript, timeline, dur):
    content = [{"type": "text", "text": INSTRUCTIONS.format(dur=dur, every=FRAME_EVERY)}]
    for i, f in enumerate(frames):
        content.append({"type": "text", "text": f"[{mmss(i * FRAME_EVERY)}]"})
        content.append({"type": "image", "source": {
            "type": "base64", "media_type": "image/jpeg",
            "data": base64.standard_b64encode(f.read_bytes()).decode("utf-8")}})
    content.append({"type": "text", "text": f"[음성 자막]\n{transcript or '(자막 없음)'}"})
    content.append({"type": "text", "text": f"[채팅 흐름]\n{timeline}"})
    content.append({"type": "text", "text": "위 기준으로 이 웃긴 장면을 끊어라."})

    response = client.beta.messages.create(
        model=MODEL,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        output_config={"effort": "high",
                       "format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{"role": "user", "content": content}],
        extra_body={"fallbacks": "default"},
    )
    if response.stop_reason == "refusal":
        raise RuntimeError(f"refused: {response.stop_details}")
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text), response.usage, response.model


def main(sp: Path):
    client = anthropic.Anthropic()
    results = []
    for label, title_no, onset, fade in MOMENTS:
        view = json.loads((sp / f"view_{title_no}.json").read_text())["data"]
        f = view["files"][0]
        msgs = [(t, m) for t, u, m in json.loads((sp / "chat_cache" / f"{f['file_info_key']}.json").read_text())]
        w0, w1 = onset - PRE, fade + POST
        clip, frames, srt = prepare(sp, title_no, w0, w1, f)
        transcript = srt_to_lines(srt) if srt.exists() else ""
        print(f"{label} frames={len(frames)} transcript_lines={transcript.count(chr(10)) + 1 if transcript else 0}", flush=True)
        r, usage, served = ask_claude(client, frames, transcript, chat_timeline(msgs, w0, w1), w1 - w0)
        results.append({"label": label, "title_no": title_no, "window": [w0, w1],
                        "A": [onset - 15, fade],
                        "B": [w0 + parse_mmss(r["start_mmss"]), w0 + parse_mmss(r["end_mmss"])],
                        "punchline": w0 + parse_mmss(r["punchline_mmss"]), "claude": r,
                        "served_by": served,
                        "tokens_in": usage.input_tokens, "tokens_out": usage.output_tokens})

    (sp / "cut_compare_claude.json").write_text(json.dumps(results, ensure_ascii=False, indent=1))
    total_in = sum(o["tokens_in"] for o in results)
    total_out = sum(o["tokens_out"] for o in results)
    for o in results:
        r = o["claude"]
        print(f"\n{o['label']} [{o['title_no']}]  model={o['served_by']}  tokens in={o['tokens_in']} out={o['tokens_out']}")
        print(f"  A (onset-15s): {fmt(o['A'][0])} ~ {fmt(o['A'][1])}  ({o['A'][1] - o['A'][0]:.0f}s)")
        print(f"  B (Claude)   : {fmt(o['B'][0])} ~ {fmt(o['B'][1])}  ({o['B'][1] - o['B'][0]:.0f}s)  punchline {fmt(o['punchline'])}  type={r['funny_type']}")
        print(f"  what : {r['what_happened']}")
        print(f"  start: {r['start_reason']}")
        print(f"  end  : {r['end_reason']}")
        print(f"  title: {r['title']}")
    print(f"\nTotal tokens in={total_in} out={total_out}  approx cost=${total_in * 4e-6 + total_out * 20e-6:.2f} (Opus 5.5 list price)")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
