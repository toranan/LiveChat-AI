"""No-install sync fix: re-align each subtitle line inside a tight window, on original and speech-band-filtered
audio, then take the median of 4 start estimates (current, whisper DTW, local-orig, local-filtered).

usage: .venv-whisperx/bin/python local_realign.py SHORT.mp4 CUES_JSON WORDS_A_JSON WORDS_B_JSON OUT_JSON
"""
import difflib
import json
import re
import statistics
import subprocess
import sys
import tempfile

import whisperx

src, cues_path, a_path, b_path, out = sys.argv[1:6]
cues = json.load(open(cues_path))
A = json.load(open(a_path))
B = json.load(open(b_path))
PAD = 0.8

audio = whisperx.load_audio(src)
with tempfile.NamedTemporaryFile(suffix=".wav") as tmp:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", src, "-ac", "1", "-ar", "16000",
                    "-af", "highpass=f=120,lowpass=f=4000,afftdn=nf=-25", tmp.name], check=True)
    audio_f = whisperx.load_audio(tmp.name)
align_model, meta = whisperx.load_align_model(language_code="ko", device="cpu")


def norm(t):
    return re.sub(r"[^\w]", "", t)


# map A words -> B words (whisper DTW) by text
sm = difflib.SequenceMatcher(a=[norm(w["w"]) for w in A], b=[norm(w["w"]) for w in B], autojunk=False)
a2b = {}
for tag, i1, i2, j1, j2 in sm.get_opcodes():
    if tag == "equal":
        for k in range(i2 - i1):
            a2b[i1 + k] = j1 + k


def eff_end(s, e, text):
    return min(e, s + 0.18 * len(norm(text)) + 0.25)


def local_align(aud, text, w0, w1):
    seg = [{"start": w0, "end": w1, "text": text}]
    res = whisperx.align(seg, align_model, meta, aud, "cpu", return_char_alignments=False)
    ws = [w for s in res["segments"] for w in s.get("words", []) if w.get("start") is not None]
    if not ws:
        return None
    return ws[0]["start"], eff_end(ws[-1]["start"], ws[-1]["end"], ws[-1]["word"])


rows = []
for c in cues:
    if not c["fixed"]:
        continue
    raw_start = c["start"] + 0.1                       # build_cues shifted starts 0.1s earlier
    in_cue = [i for i, w in enumerate(A) if raw_start - 0.05 <= w["s"] <= c["end"]]
    b_starts = [B[a2b[i]]["s"] for i in in_cue if i in a2b]
    est = {"current": raw_start}
    if b_starts:
        est["whisper"] = b_starts[0]
    text = c["fixed"].replace("ㅈㄴ", "존나")
    w0 = max(0.0, min([raw_start] + b_starts[:1]) - PAD)
    w1 = c["end"] + PAD
    ends = [c["end"] - 0.35]
    for name, aud in (("local", audio), ("local_filt", audio_f)):
        r = local_align(aud, text, w0, w1)
        if r:
            est[name] = r[0]
            ends.append(r[1])
    start = statistics.median(est.values())
    spread = max(est.values()) - min(est.values())
    rows.append({"text": c["text"], "fixed": c["fixed"], "est": est, "start_raw": start,
                 "end_raw": statistics.median(ends), "spread": spread})

# lead-in 0.1s, hold 0.35s, no overlap, min 0.5s
for k, r in enumerate(rows):
    r["start"] = max(0.0, r["start_raw"] - 0.1)
for k, r in enumerate(rows):
    limit = rows[k + 1]["start"] - 0.05 if k + 1 < len(rows) else 1e9
    r["end"] = max(min(max(r["end_raw"] + 0.35, r["start"] + 0.5), limit), r["start"] + 0.2)
json.dump(rows, open(out, "w"), ensure_ascii=False, indent=1)

print(f"{'line':<22}{'current':>8}{'whisper':>8}{'local':>8}{'filt':>8}{'->new':>8}  spread")
for r in rows:
    e = r["est"]
    f = lambda k: f"{e[k]:8.2f}" if k in e else f"{'-':>8}"
    flag = "  <-- moved" if abs(r["start_raw"] - e["current"]) > 0.3 else ""
    print(f"{r['fixed'][:20]:<22}{f('current')}{f('whisper')}{f('local')}{f('local_filt')}{r['start_raw']:8.2f}  {r['spread']:.2f}{flag}")
