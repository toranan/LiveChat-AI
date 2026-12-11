"""Cross-check word timings of short #3: current words (wav2vec2 / gapfill) vs faster-whisper DTW word timestamps.

usage: .venv-whisperx/bin/python sync_check.py SHORT.mp4 WORDS_JSON OUT_JSON "HINT"
"""
import difflib
import json
import re
import sys

import whisperx
from faster_whisper import WhisperModel

src, words_path, out, hint = sys.argv[1:5]
A = json.load(open(words_path))
audio = whisperx.load_audio(src)
model = WhisperModel("large-v3-turbo", device="cpu", compute_type="int8")
segs, _ = model.transcribe(audio, language="ko", vad_filter=False, condition_on_previous_text=False,
                           beam_size=5, initial_prompt=hint, word_timestamps=True)
B = [{"w": w.word.strip(), "s": w.start, "e": w.end} for s in segs for w in (s.words or []) if w.word.strip()]
json.dump(B, open(out, "w"), ensure_ascii=False)


def norm(t):
    return re.sub(r"[^\w]", "", t)


sm = difflib.SequenceMatcher(a=[norm(w["w"]) for w in A], b=[norm(w["w"]) for w in B], autojunk=False)
print(f"{'word':<14}{'current':>9}{'whisper':>9}{'diff':>7}")
for tag, i1, i2, j1, j2 in sm.get_opcodes():
    if tag == "equal":
        for a, b in zip(A[i1:i2], B[j1:j2]):
            d = a["s"] - b["s"]
            flag = "  <-- " if abs(d) > 0.4 else ""
            print(f"{a['w'][:12]:<14}{a['s']:9.2f}{b['s']:9.2f}{d:+7.2f}{flag}")
    else:
        print(f"  ({tag}) current: {' '.join(w['w'] for w in A[i1:i2])[:40]} | whisper: {' '.join(w['w'] for w in B[j1:j2])[:40]}")
