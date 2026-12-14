"""Render vertical shorts (title + 16:9 video centered, reference-image style) from Claude's cuts.

usage: .venv/bin/python make_shorts.py SCRATCH_DIR OUT_DIR
"""
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urljoin

from PIL import Image, ImageDraw, ImageFont

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36")
REF = "https://vod.sooplive.co.kr/"
FONT = str(Path(__file__).resolve().parents[2] / "Pretendard-Black.otf")
W, H = 1080, 1920
VIDEO_H = 608                      # 1080 wide 16:9
VIDEO_Y = (H - VIDEO_H) // 2       # 656
WHITE, YELLOW = (255, 255, 255, 255), (255, 204, 51, 255)

# Claude's titles (unchanged wording), split into white setup / yellow punch.
TITLES = {
    "#1": ("중계 렉 걸리자 현장 직캠으로 갈아탄 김민교ㅋㅋ", "뿌꾸 혓바닥 세리머니까지"),
    "#2": ("앵콜 놓칠까 봐", "'다시 봐 다시 봐' 외치는 민교ㅋㅋㅋ"),
    "#3": ("0:3에서 넣은 한 골에", "이 악물고 팔돌하는 공방 아재ㅋㅋㅋ"),
}
CREDIT = "SOOP 김민교 · 2026.12.07 방송"


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": REF})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", errors="replace")


def best_variant(master_url):
    lines = [l.strip() for l in fetch(master_url).splitlines() if l.strip()]
    best = None
    for i, l in enumerate(lines):
        if l.startswith("#EXT-X-STREAM-INF"):
            bw = int(re.search(r"BANDWIDTH=(\d+)", l).group(1))
            if best is None or bw > best[0]:
                best = (bw, urljoin(master_url, lines[i + 1]))
    return best[1] if best else master_url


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


def title_png(setup, punch, path: Path):
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    max_w = W - 100
    for size in (76, 70, 64, 58):  # shrink until the block fits above the video
        font = ImageFont.truetype(FONT, size)
        rows = [(l, WHITE) for l in wrap(d, setup, font, max_w)] + \
               [(l, YELLOW) for l in wrap(d, punch, font, max_w)]
        lh = int(size * 1.22)
        if len(rows) * lh <= 420:
            break
    y = VIDEO_Y - 36 - len(rows) * lh
    for line, color in rows:
        x = (W - d.textlength(line, font=font)) / 2
        d.text((x, y), line, font=font, fill=color, stroke_width=3, stroke_fill=(0, 0, 0, 255))
        y += lh
    cfont = ImageFont.truetype(FONT, 30)
    cx = (W - d.textlength(CREDIT, font=cfont)) / 2
    d.text((cx, H - 150), CREDIT, font=cfont, fill=(150, 150, 150, 255))
    img.save(path)


def main(sp: Path, out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    cuts = json.loads((sp / "cut_compare_claude.json").read_text())
    for c in cuts:
        label, title_no = c["label"], c["title_no"]
        start, end = c["B"]
        view = json.loads((sp / f"view_{title_no}.json").read_text())["data"]
        src = best_variant(view["files"][0]["file"])
        png = sp / f"title_{label[1:]}.png"
        title_png(*TITLES[label], png)
        out = out_dir / f"short{label[1:]}_{title_no}_{int(start)}-{int(end)}.mp4"
        fc = (f"color=c=black:s={W}x{H}:r=30[bg];"
              f"[0:v]scale={W}:-2,setsar=1[vid];"
              f"[bg][vid]overlay=0:{VIDEO_Y}:shortest=1[base];"
              f"[base][1:v]overlay=0:0[v]")
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                        "-user_agent", UA, "-headers", f"Referer: {REF}\r\n",
                        "-ss", f"{start:.2f}", "-t", f"{end - start:.2f}", "-i", src,
                        "-i", str(png),
                        "-filter_complex", fc, "-map", "[v]", "-map", "0:a?",
                        "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)],
                       check=True)
        # preview frame from the punchline for a visual check
        pv = sp / f"preview_{label[1:]}.jpg"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                        "-ss", f"{max(0.0, c['punchline'] - start):.2f}", "-i", str(out),
                        "-frames:v", "1", "-vf", "scale=360:-2", str(pv)], check=True)
        dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                    "-of", "csv=p=0", str(out)], capture_output=True, text=True).stdout)
        print(f"{label} -> {out}  ({dur:.1f}s, {out.stat().st_size / 1e6:.1f}MB)")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
