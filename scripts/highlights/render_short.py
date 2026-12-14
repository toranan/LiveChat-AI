"""Render one vertical short: 9:16 frame, two-line title (white / yellow), burned subtitle cues.

Works on multi-part SOOP VODs (finds the part that holds START) and on Windows (ffmpeg found even when winget has
not refreshed PATH). Cues come from cue_timing.py ({"start", "end", "fixed"} in seconds from START).

Two passes. render_base downloads the cut and draws the frame and title; it needs no cue times, so the build runs it
while the aligners work. finish burns the subtitles onto that base. Both use the NVIDIA encoder when it works and
fall back to libx264.

usage: python render_short.py VIEW_JSON START END "TITLE" "CREDIT" CUES_JSON OUT_MP4
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import add_subtitles as ad  # noqa: E402
import eval_clips as ec     # noqa: E402
import make_shorts as ms    # noqa: E402
import render_titled as rt  # noqa: E402

NVENC = ["-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq", "-rc", "vbr", "-cq", "19", "-b:v", "0"]
_venc = None


def venc() -> list[str]:
    """NVENC if a one-frame test encode works, else libx264 (crf 20)."""
    global _venc
    if _venc is None:
        test = subprocess.run([ec.ffmpeg(), "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                               "color=c=black:s=256x256:d=0.1", *NVENC, "-f", "null", "-"], capture_output=True)
        _venc = NVENC if test.returncode == 0 else ad.X264
    return _venc


def _ffmpeg_on_path() -> str:
    ff = ec.ffmpeg()
    os.environ["PATH"] = str(Path(ff).parent) + os.pathsep + os.environ.get("PATH", "")
    return ff


def render_base(view_path, start, end, title, credit, base_out) -> None:
    """Cut start..end from the VOD into the 9:16 frame with the title; no subtitles yet."""
    start, end = float(start), float(end)
    ff = _ffmpeg_on_path()
    view = json.loads(Path(view_path).read_text(encoding="utf-8"))["data"]
    url, local = ec.locate(view["files"], start)
    src = ms.best_variant(url)
    base_out = Path(base_out)
    with tempfile.TemporaryDirectory() as tmp:
        ms.CREDIT = credit
        png = Path(tmp) / "title.png"
        l1, l2, size = rt.title_png_2lines(title, png)
        print(f"title ({size}px): [{l1}] / [{l2}]")
        fc = (f"color=c=black:s={ms.W}x{ms.H}:r=30[bg];[0:v]scale={ms.W}:-2,setsar=1[vid];"
              f"[bg][vid]overlay=0:{ms.VIDEO_Y}:shortest=1[base];[base][1:v]overlay=0:0[v]")
        subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y",
                        "-user_agent", ms.UA, "-headers", f"Referer: {ms.REF}\r\n",
                        "-ss", f"{local:.2f}", "-t", f"{end - start:.2f}", "-i", src, "-i", str(png),
                        "-filter_complex", fc, "-map", "[v]", "-map", "0:a?",
                        *venc(), "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(base_out)], check=True)


def finish(base, cues_path, out_path, duration) -> None:
    """Burn the timed cues onto a base from render_base."""
    _ffmpeg_on_path()
    cues = json.loads(Path(cues_path).read_text(encoding="utf-8"))
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        ad.burn(Path(base), cues, [c["fixed"] for c in cues], Path(tmp), out, float(duration), venc())
    print(f"-> {out}")


def main(view_path, start, end, title, credit, cues_path, out_path):
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp) / "base.mp4"
        render_base(view_path, start, end, title, credit, base)
        finish(base, cues_path, out_path, float(end) - float(start))


if __name__ == "__main__":
    main(*sys.argv[1:8])
