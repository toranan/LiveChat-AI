"""Gap fill: keep the primary (pyannote-VAD whisperx) words, and re-transcribe only gaps >= MIN_GAP s
with no VAD + scene hint, then wav2vec2-align the gap words. Low-confidence / prompt-echo output is dropped.

usage: .venv-whisperx/bin/python gapfill.py AUDIO_SRC PRIMARY_WORDS_JSON OFFSET OUT_JSON "HINT"
  PRIMARY_WORDS_JSON times + OFFSET = times in AUDIO_SRC
"""
import json
import sys

import whisperx
from faster_whisper import WhisperModel

SR = 16000
MIN_GAP = 3.0
src, prim_path, offset, out, hint = sys.argv[1], sys.argv[2], float(sys.argv[3]), sys.argv[4], sys.argv[5]
audio = whisperx.load_audio(src)
dur = len(audio) / SR
prim = [{"w": w["w"], "s": w["s"] + offset, "e": w["e"] + offset, "src": "primary"}
        for w in json.load(open(prim_path)) if -1 < w["s"] + offset < dur + 1]


def eff_end(w):
    return min(w["e"], w["s"] + 0.18 * len(w["w"].rstrip(".!?")) + 0.25)


prim.sort(key=lambda w: w["s"])
# bounds = [0, s1, e1, s2, e2, ..., sN, eN, dur]; gaps are (0,s1), (e1,s2), ..., (eN,dur)
bounds = [0.0] + [x for w in prim for x in (w["s"], eff_end(w))] + [dur]
gaps = [(bounds[i], bounds[i + 1]) for i in range(0, len(bounds) - 1, 2) if bounds[i + 1] - bounds[i] >= MIN_GAP]
print("gaps:", [(round(a, 2), round(b, 2)) for a, b in gaps])

model = WhisperModel("large-v3-turbo", device="cpu", compute_type="int8")
filled, raw_segments = [], []
for g0, g1 in gaps:
    a0, a1 = max(0.0, g0 - 0.3), min(dur, g1 + 0.3)
    clip = audio[int(a0 * SR): int(a1 * SR)]
    segs, _ = model.transcribe(clip, language="ko", vad_filter=False, condition_on_previous_text=False,
                               beam_size=5, initial_prompt=hint, no_speech_threshold=None, log_prob_threshold=None,
                               word_timestamps=True)
    keep, prev_text = [], None
    for s in segs:
        text = s.text.strip()
        reason = None
        if s.avg_logprob < -1.0:
            reason = f"low confidence {s.avg_logprob:.2f}"
        elif s.compression_ratio > 2.4:
            reason = "repetitive"
        elif len(text) > 8 and text.rstrip(".") in hint:
            reason = "echoes the hint"
        elif text == prev_text:
            reason = "repeats the previous segment"
        prev_text = text
        print(f"  gap {g0:.1f}-{g1:.1f}: {s.start + a0:6.2f}-{s.end + a0:6.2f} {text!r} "
              f"logprob={s.avg_logprob:.2f} -> {'DROP ' + reason if reason else 'keep'}")
        raw_segments.append({"s": s.start + a0, "e": s.end + a0, "text": text, "dropped": reason})
        if not reason:
            keep.append(s)
    # shouted speech breaks wav2vec2 alignment, so use whisper's own word timestamps inside gaps
    for seg in keep:
        for w in seg.words or []:
            ws, we = w.start + a0, w.end + a0
            if w.word.strip() and g0 + 0.05 <= ws and we <= g1 - 0.15:
                filled.append({"w": w.word.strip(), "s": ws, "e": we, "src": "gapfill"})

words = sorted(prim + filled, key=lambda w: w["s"])
json.dump(words, open(out, "w"), ensure_ascii=False)
json.dump(raw_segments, open(out.replace(".json", "_segments.json"), "w"), ensure_ascii=False)
print("filled words:", " ".join(f"{w['w']}[{w['s']:.2f}-{w['e']:.2f}]" for w in filled))
