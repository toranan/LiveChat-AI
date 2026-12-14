"""Add subtitles to rendered shorts: whisperx (timing + draft text) -> Claude proofread -> PNG overlay.

ffmpeg here has no libass/drawtext, so each cue is drawn as a PNG and fed through the concat demuxer.
usage (project root, .env sourced): .venv/bin/python add_subtitles.py SCRATCH_DIR SHORTS_DIR
"""
import json
import re
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

MODEL = "claude-opus-5-5"
PROJECT = str(Path(__file__).resolve().parents[2])
WHISPER_PY = f"{PROJECT}/.venv-whisperx/bin/python"
FONT = f"{PROJECT}/Pretendard-Black.otf"
W, H = 1080, 1920
SUB_TOP = 656 + 608 + 48   # just below the video
LAUGH = ("ㅋㅋ", "ㅎㅎ")

SCHEMA = {
    "type": "object",
    "properties": {
        "cues": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"i": {"type": "integer"}, "text": {"type": "string"}},
                "required": ["i", "text"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["cues"],
    "additionalProperties": False,
}

PROOFREAD = """다음은 SOOP 스트리머 김민교 방송 숏폼의 whisper 자동 자막이다. 오인식을 교정하라.

[장면 설명]
{what}

[이 장면 채팅에 나온 단어/이름 참고]
{chat}

[규칙]
- 각 줄의 i는 그대로 두고 text만 고친다. 줄 수를 바꾸지 않는다.
- 들리는 말을 받아쓴 것이므로 내용을 새로 지어내지 말 것. 맥락상 명백한 오인식(이름, 게임 용어, 말장난)만 고친다.
- 자연스러운 한국어 띄어쓰기로 맞추고, 말투·비속어·감탄사는 그대로 둔다.
- 무슨 말인지 도저히 알 수 없거나 whisper가 지어낸 것 같은 줄은 text를 빈 문자열로.
- 한 줄은 자막으로 보기 좋게 짧게 유지(대략 20자 이내).

[자막]
{cues}"""


def parse_srt(path: Path):
    cues = []
    for block in path.read_text(encoding="utf-8").strip().split("\n\n"):
        parts = block.strip().splitlines()
        if len(parts) < 3:
            continue
        m = re.match(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)", parts[1])
        if not m:
            continue
        h, mi, s, ms, h2, mi2, s2, ms2 = map(int, m.groups())
        cues.append({"start": h * 3600 + mi * 60 + s + ms / 1000,
                     "end": h2 * 3600 + mi2 * 60 + s2 + ms2 / 1000,
                     "text": " ".join(parts[2:]).strip()})
    return cues


def chat_hints(sp: Path, title_no: str, start: float, end: float) -> str:
    view = json.loads((sp / f"view_{title_no}.json").read_text())["data"]
    f = view["files"][0]
    msgs = json.loads((sp / "chat_cache" / f"{f['file_info_key']}.json").read_text())
    lines = [m.strip()[:30] for t, u, m in msgs
             if start - 10 <= t <= end + 10 and not any(w in m for w in LAUGH) and len(m.strip()) >= 2]
    return " / ".join(lines[:80])


def proofread(client, cues, what, chat):
    listing = "\n".join(f'{{"i": {i}, "text": {json.dumps(c["text"], ensure_ascii=False)}}}'
                        for i, c in enumerate(cues))
    resp = client.beta.messages.create(
        model=MODEL, max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{"role": "user", "content": PROOFREAD.format(what=what, chat=chat, cues=listing)}],
        extra_body={"fallbacks": "default"},
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError(f"refused: {resp.stop_details}")
    fixed = json.loads(next(b.text for b in resp.content if b.type == "text"))["cues"]
    by_i = {c["i"]: c["text"].strip() for c in fixed}
    if set(by_i) != set(range(len(cues))):
        print("  [warn] proofread changed cue count; keeping whisper text")
        return [c["text"] for c in cues], resp.usage
    return [by_i[i] for i in range(len(cues))], resp.usage


def wrap(draw, text, font, max_w):
    words, lines, cur = text.split(" "), [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if draw.textlength(trial, font=font) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def cue_png(text: str, path: Path):
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    if text:
        d = ImageDraw.Draw(img)
        font = ImageFont.truetype(FONT, 60)
        y = SUB_TOP
        for line in wrap(d, text, font, W - 120)[:2]:
            x = (W - d.textlength(line, font=font)) / 2
            d.text((x, y), line, font=font, fill=(255, 255, 255, 255), stroke_width=5, stroke_fill=(0, 0, 0, 255))
            y += 76
    img.save(path)


X264 = ["-c:v", "libx264", "-preset", "medium", "-crf", "20"]


def burn(short: Path, cues, texts, work: Path, out: Path, duration: float, venc=None):
    """venc: video encoder args (default libx264 medium, crf 20)."""
    blank = work / "blank.png"
    cue_png("", blank)
    entries, cursor = [], 0.0
    for k, (c, text) in enumerate(zip(cues, texts)):
        if not text:
            continue
        s, e = max(c["start"], cursor), min(c["end"], duration)
        if e - s < 0.15:
            continue
        if s > cursor:
            entries.append((blank, s - cursor))
        png = work / f"cue_{k:03d}.png"
        cue_png(text, png)
        entries.append((png, e - s))
        cursor = e
    if cursor < duration:
        entries.append((blank, duration - cursor))
    lst = work / "subs.txt"
    # posix paths: the concat demuxer would read Windows backslashes as escapes
    lst.write_text("".join(f"file '{p.as_posix()}'\nduration {d:.3f}\n" for p, d in entries)
                   + f"file '{entries[-1][0].as_posix()}'\n", encoding="utf-8")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-i", str(short), "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-filter_complex", "[1:v]format=rgba[s];[0:v][s]overlay=0:0:eof_action=pass[v]",
                    "-map", "[v]", "-map", "0:a?", *(venc or X264),
                    "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", str(out)], check=True)


def main(sp: Path, shorts_dir: Path):
    import anthropic  # only the proofread step needs it; burn() is reused by renderers without the SDK

    client = anthropic.Anthropic()
    cuts = {c["label"][1:]: c for c in json.loads((sp / "cut_compare_claude.json").read_text())}
    for short in sorted(shorts_dir.glob("short?_*.mp4")):
        if short.stem.endswith("_sub"):
            continue
        n = short.name[5]
        c = cuts[n]
        work = sp / f"subs_{n}"
        work.mkdir(exist_ok=True)
        srt = work / "whisper.srt"
        if not srt.exists():
            subprocess.run([WHISPER_PY, "-m", "chat_cut.whisperx_worker", "--input", str(short),
                            "--output", str(srt), "--model", "large-v3-turbo", "--language", "ko"],
                           check=True, cwd=PROJECT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cues = parse_srt(srt)
        texts, usage = proofread(client, cues, c["claude"]["what_happened"],
                                 chat_hints(sp, c["title_no"], *c["B"]))
        (work / "proofread.json").write_text(json.dumps(
            [{"start": q["start"], "end": q["end"], "whisper": q["text"], "fixed": t} for q, t in zip(cues, texts)],
            ensure_ascii=False, indent=1))
        duration = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                         "-of", "csv=p=0", str(short)], capture_output=True, text=True).stdout)
        out = short.with_name(short.stem + "_sub.mp4")
        burn(short, cues, texts, work, out, duration)
        changed = sum(1 for q, t in zip(cues, texts) if q["text"] != t)
        print(f"#{n} cues={len(cues)} changed_by_claude={changed} tokens in={usage.input_tokens} out={usage.output_tokens} -> {out.name}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
