"""Render short #3 from an existing cues.json (no ASR / API calls).

usage: .venv/bin/python render_from_cues.py SCRATCH_DIR OUT_DIR CUES_JSON TAG
"""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import add_subtitles as ad   # noqa: E402
import render_titled as rt   # noqa: E402

START, END = 7338.76, 7395.75
TITLE = "0:3에서 한 골 넣고 이 악물고 팔돌하는 공방 아재 ㅋㅋㅋㅋ"


def main(sp: Path, out_dir: Path, cues_path: Path, tag: str):
    rows = json.loads(cues_path.read_text())
    cut = next(c for c in json.loads((sp / "cut_compare_claude.json").read_text()) if c["label"] == "#3")
    view = json.loads((sp / f"view_{cut['title_no']}.json").read_text())["data"]
    src = rt.ms.best_variant(view["files"][0]["file"])
    png = sp / f"title_{tag}_3.png"
    rt.title_png_2lines(TITLE, png)
    dur = END - START
    base = out_dir / f"short3_{tag}_{cut['title_no']}_{int(START)}-{int(END)}.mp4"
    fc = (f"color=c=black:s={rt.ms.W}x{rt.ms.H}:r=30[bg];[0:v]scale={rt.ms.W}:-2,setsar=1[vid];"
          f"[bg][vid]overlay=0:{rt.ms.VIDEO_Y}:shortest=1[base];[base][1:v]overlay=0:0[v]")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-user_agent", rt.ms.UA, "-headers", f"Referer: {rt.ms.REF}\r\n",
                    "-ss", f"{START:.2f}", "-t", f"{dur:.2f}", "-i", src, "-i", str(png),
                    "-filter_complex", fc, "-map", "[v]", "-map", "0:a?",
                    "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(base)], check=True)
    work = sp / f"subs_{tag}_3_render"
    work.mkdir(exist_ok=True)
    out = base.with_name(base.stem + "_sub.mp4")
    ad.burn(base, rows, [r["fixed"] for r in rows], work, out, dur)
    base.unlink()
    print(f"-> {out}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
