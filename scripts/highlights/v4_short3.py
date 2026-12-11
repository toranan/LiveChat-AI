"""Short #3 v4: gap-filled words -> cues -> Claude proofread (drop game commentary) -> render with title.

usage (project root, .env sourced): .venv/bin/python v4_short3.py SCRATCH_DIR OUT_DIR
"""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import add_subtitles as ad          # noqa: E402
import refine_and_render as rr      # noqa: E402
import render_titled as rt          # noqa: E402

import anthropic  # noqa: E402

START, END = 7338.76, 7395.75
TITLE = "0:3에서 한 골 넣고 이 악물고 팔돌하는 공방 아재 ㅋㅋㅋㅋ"

ad.PROOFREAD = ad.PROOFREAD.replace(
    "- 한 줄은 자막으로 보기 좋게",
    "- 게임(FIFA) 해설·중계 음성(예: '~성공합니다', '골키퍼와의 심리전')은 스트리머 말이 아니므로 text를 빈 문자열로.\n"
    "- 바로 앞 줄과 같은 말이 잘못 반복된 줄은 빈 문자열로.\n"
    "- 한 줄은 자막으로 보기 좋게")


def main(sp: Path, out_dir: Path):
    dur = END - START
    words = json.loads((sp / "subs_v4_3" / "words_gapfill.json").read_text())   # short-relative
    cues = rr.build_cues(words, 0.0, dur)
    cut = next(c for c in json.loads((sp / "cut_compare_claude.json").read_text()) if c["label"] == "#3")
    texts, usage = ad.proofread(anthropic.Anthropic(), cues, cut["claude"]["what_happened"],
                                ad.chat_hints(sp, cut["title_no"], START, END))
    rows = [{**q, "fixed": t} for q, t in zip(cues, texts)]
    (sp / "subs_v4_3" / "cues.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    for q in rows:
        mark = "  " if q["text"] == q["fixed"] else "✎ "
        print(f"{mark}{q['start']:5.1f}-{q['end']:5.1f}  {q['text'][:30]:<32}"
              + ("" if q["text"] == q["fixed"] else f"→ {q['fixed'] or '(삭제)'}"))
    print(f"proofread tokens in={usage.input_tokens} out={usage.output_tokens}")

    # render: same as render_titled.main but with v4 cues
    view = json.loads((sp / f"view_{cut['title_no']}.json").read_text())["data"]
    src = rt.ms.best_variant(view["files"][0]["file"])
    png = sp / "title_v4_3.png"
    rt.title_png_2lines(TITLE, png)
    base = out_dir / f"short3_v4_{cut['title_no']}_{int(START)}-{int(END)}.mp4"
    fc = (f"color=c=black:s={rt.ms.W}x{rt.ms.H}:r=30[bg];[0:v]scale={rt.ms.W}:-2,setsar=1[vid];"
          f"[bg][vid]overlay=0:{rt.ms.VIDEO_Y}:shortest=1[base];[base][1:v]overlay=0:0[v]")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-user_agent", rt.ms.UA, "-headers", f"Referer: {rt.ms.REF}\r\n",
                    "-ss", f"{START:.2f}", "-t", f"{dur:.2f}", "-i", src, "-i", str(png),
                    "-filter_complex", fc, "-map", "[v]", "-map", "0:a?",
                    "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(base)], check=True)
    work = sp / "subs_v4_3" / "render"
    work.mkdir(exist_ok=True)
    out = base.with_name(base.stem + "_sub.mp4")
    ad.burn(base, cues, texts, work, out, dur)
    base.unlink()
    print(f"-> {out}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
