"""v2 shorts: snap Claude's cut points to speech pauses using word timings, word-timed subtitles,
Claude proofread, render (title + video + subtitles).

usage (project root, .env sourced): .venv/bin/python refine_and_render.py SCRATCH_DIR OUT_DIR
"""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import add_subtitles as ad  # noqa: E402
import make_shorts as ms    # noqa: E402

import anthropic  # noqa: E402

PUNCT = (".", "!", "?")


def eff_end(w):
    # whisperx often stretches a word over the following silence; cap by word length
    return min(w["e"], w["s"] + 0.18 * len(w["w"].rstrip(".!?")) + 0.25)


def is_final(w):
    return w["w"].endswith(PUNCT)


def snap_end(words, e0):
    """Finish the sentence in progress at e0 (look ahead up to 4s), then add a short tail."""
    for i, w in enumerate(words):
        if w["s"] > e0 + 4:
            break
        if eff_end(w) < e0 - 0.2:
            continue
        nxt = words[i + 1] if i + 1 < len(words) else None
        gap = (nxt["s"] - eff_end(w)) if nxt else 9.0
        if is_final(w) or gap >= 0.6:
            return eff_end(w) + max(0.0, min(0.4, gap - 0.05))
    prev = [w for w in words if eff_end(w) <= e0 and is_final(w)]
    return eff_end(prev[-1]) + 0.3 if prev else e0


def snap_start(words, s0):
    """Never start mid-sentence: move back to the start of the sentence that s0 falls in (max 5s)."""
    idx = next((i for i, w in enumerate(words) if eff_end(w) >= s0), None)
    if idx is None:
        return s0
    j = idx
    while j > 0:
        prev = words[j - 1]
        if is_final(prev) or words[j]["s"] - eff_end(prev) >= 0.6 or s0 - prev["s"] > 5:
            break
        j -= 1
    return max(0.0, min(s0, words[j]["s"] - 0.25))


def build_cues(words, a, b):
    ws = [w for w in words if a - 0.05 <= w["s"] < b - 0.2]
    cues, cur = [], []
    for i, w in enumerate(ws):
        cur.append(w)
        nxt = ws[i + 1] if i + 1 < len(ws) else None
        text = " ".join(x["w"] for x in cur)
        gap = (nxt["s"] - eff_end(w)) if nxt else 9.0
        if nxt is None or is_final(w) or gap >= 0.4 or len(text.replace(" ", "")) >= 13:
            cues.append({"start": cur[0]["s"], "end": eff_end(cur[-1]), "text": text.replace(".", "").strip()})
            cur = []
    starts = [max(a, c["start"] - 0.1) for c in cues]          # appear 0.1s before speech
    for k, c in enumerate(cues):
        c["start"] = starts[k]
        limit = starts[k + 1] - 0.05 if k + 1 < len(cues) else b
        c["end"] = min(max(c["end"] + 0.35, c["start"] + 0.5), limit)
        c["end"] = max(c["end"], c["start"] + 0.2)
    return [{"start": c["start"] - a, "end": c["end"] - a, "text": c["text"]} for c in cues]


def render_base(c, start, end, out: Path, sp: Path):
    label, title_no = c["label"], c["title_no"]
    view = json.loads((sp / f"view_{title_no}.json").read_text())["data"]
    src = ms.best_variant(view["files"][0]["file"])
    png = sp / f"title_{label[1:]}.png"
    ms.title_png(*ms.TITLES[label], png)
    fc = (f"color=c=black:s={ms.W}x{ms.H}:r=30[bg];"
          f"[0:v]scale={ms.W}:-2,setsar=1[vid];"
          f"[bg][vid]overlay=0:{ms.VIDEO_Y}:shortest=1[base];"
          f"[base][1:v]overlay=0:0[v]")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-user_agent", ms.UA, "-headers", f"Referer: {ms.REF}\r\n",
                    "-ss", f"{start:.2f}", "-t", f"{end - start:.2f}", "-i", src, "-i", str(png),
                    "-filter_complex", fc, "-map", "[v]", "-map", "0:a?",
                    "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)], check=True)


def main(sp: Path, out_dir: Path):
    client = anthropic.Anthropic()
    for c in json.loads((sp / "cut_compare_claude.json").read_text()):
        n, title_no = c["label"][1:], c["title_no"]
        w0, w1 = c["window"]
        words = json.loads((sp / "clips" / f"{title_no}_{w0}_{w1}.words.json").read_text())
        words = [{"w": w["w"], "s": w["s"] + w0, "e": w["e"] + w0} for w in words]   # -> VOD seconds
        s0, e0 = c["B"]
        start, end = snap_start(words, s0), snap_end(words, e0)
        print(f"#{n} cut {s0:.2f}-{e0:.2f}  ->  {start:.2f}-{end:.2f}   (start {start - s0:+.2f}s, end {end - e0:+.2f}s)")

        base = out_dir / f"short{n}_v2_{title_no}_{int(start)}-{int(end)}.mp4"
        render_base(c, start, end, base, sp)
        cues = build_cues(words, start, end)
        texts, usage = ad.proofread(client, cues, c["claude"]["what_happened"],
                                    ad.chat_hints(sp, title_no, start, end))
        work = sp / f"subs_v2_{n}"
        work.mkdir(exist_ok=True)
        (work / "cues.json").write_text(json.dumps(
            [{**q, "fixed": t} for q, t in zip(cues, texts)], ensure_ascii=False, indent=1))
        out = base.with_name(base.stem + "_sub.mp4")
        ad.burn(base, cues, texts, work, out, end - start)
        base.unlink()
        print(f"   cues={len(cues)} changed={sum(q['text'] != t for q, t in zip(cues, texts))} -> {out.name}")
        last = [(q, t) for q, t in zip(cues, texts) if t][-2:]
        for q, t in last:
            print(f"   last cue {q['start']:.2f}-{q['end']:.2f}s  {t}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
