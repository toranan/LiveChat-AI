"""Re-render a v2 short with a one-sentence title split into 2 balanced lines (white / yellow),
reusing the already-proofread subtitle cues (no API calls).

usage: .venv/bin/python render_titled.py SCRATCH_DIR OUT_DIR N START END "TITLE"
"""
import json
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
import add_subtitles as ad  # noqa: E402
import make_shorts as ms    # noqa: E402


def title_png_2lines(title: str, path: Path):
    img = Image.new("RGBA", (ms.W, ms.H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    max_w = ms.W - 90
    # "line one | line two" forces the break; otherwise the most balanced split between words is used
    forced = [p.strip() for p in title.split("|")] if "|" in title else None
    words = title.split(" ")
    for size in range(84, 46, -2):
        font = ImageFont.truetype(ms.FONT, size)
        best = None
        splits = [tuple(forced)] if forced else [(" ".join(words[:k]), " ".join(words[k:]))
                                                 for k in range(1, len(words))]
        for a, b in splits:
            wa, wb = d.textlength(a, font=font), d.textlength(b, font=font)
            if max(wa, wb) <= max_w and (best is None or abs(wa - wb) < best[0]):
                best = (abs(wa - wb), a, b)
        if best:
            break
    _, line1, line2 = best
    lh = int(size * 1.22)
    y = ms.VIDEO_Y - 40 - 2 * lh
    for line, color in ((line1, ms.WHITE), (line2, ms.YELLOW)):
        x = (ms.W - d.textlength(line, font=font)) / 2
        d.text((x, y), line, font=font, fill=color, stroke_width=3, stroke_fill=(0, 0, 0, 255))
        y += lh
    cfont = ImageFont.truetype(ms.FONT, 30)
    d.text(((ms.W - d.textlength(ms.CREDIT, font=cfont)) / 2, ms.H - 150), ms.CREDIT,
           font=cfont, fill=(150, 150, 150, 255))
    img.save(path)
    return line1, line2, size


def main(sp: Path, out_dir: Path, n: str, start: float, end: float, title: str):
    cut = next(c for c in json.loads((sp / "cut_compare_claude.json").read_text()) if c["label"] == f"#{n}")
    view = json.loads((sp / f"view_{cut['title_no']}.json").read_text())["data"]
    src = ms.best_variant(view["files"][0]["file"])
    png = sp / f"title_v3_{n}.png"
    l1, l2, size = title_png_2lines(title, png)
    print(f"title lines ({size}px): [{l1}] / [{l2}]")
    base = out_dir / f"short{n}_v3_{cut['title_no']}_{int(start)}-{int(end)}.mp4"
    fc = (f"color=c=black:s={ms.W}x{ms.H}:r=30[bg];[0:v]scale={ms.W}:-2,setsar=1[vid];"
          f"[bg][vid]overlay=0:{ms.VIDEO_Y}:shortest=1[base];[base][1:v]overlay=0:0[v]")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-user_agent", ms.UA, "-headers", f"Referer: {ms.REF}\r\n",
                    "-ss", f"{start:.2f}", "-t", f"{end - start:.2f}", "-i", src, "-i", str(png),
                    "-filter_complex", fc, "-map", "[v]", "-map", "0:a?",
                    "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(base)], check=True)
    cues = json.loads((sp / f"subs_v2_{n}" / "cues.json").read_text())
    work = sp / f"subs_v3_{n}"
    work.mkdir(exist_ok=True)
    out = base.with_name(base.stem + "_sub.mp4")
    ad.burn(base, cues, [q["fixed"] for q in cues], work, out, end - start)
    base.unlink()
    print(f"-> {out}")


if __name__ == "__main__":
    a = sys.argv
    main(Path(a[1]), Path(a[2]), a[3], float(a[4]), float(a[5]), a[6])
