"""Probe whisperx on one short: default VAD vs lower VAD thresholds, print word timings in given ranges.

usage: .venv-whisperx/bin/python whisper_probe.py INPUT OUT_JSON
"""
import json
import sys

import whisperx

src, out = sys.argv[1], sys.argv[2]
audio = whisperx.load_audio(src)
align_model, meta = whisperx.load_align_model(language_code="ko", device="cpu")
results = {}
for name, vad in (("default", None), ("low_vad", {"vad_onset": 0.2, "vad_offset": 0.15})):
    kw = {"compute_type": "int8", "language": "ko"}
    if vad:
        kw["vad_options"] = vad
    model = whisperx.load_model("large-v3-turbo", "cpu", **kw)
    res = model.transcribe(audio, batch_size=8, language="ko")
    aligned = whisperx.align(res["segments"], align_model, meta, audio, "cpu", return_char_alignments=False)
    words = [{"w": w["word"], "s": w.get("start"), "e": w.get("end")}
             for seg in aligned["segments"] for w in seg.get("words", [])]
    segs = [{"s": s["start"], "e": s["end"], "t": s["text"]} for s in aligned["segments"]]
    results[name] = {"segments": segs, "words": words}
    print(f"== {name}: segments={len(segs)} words={len(words)}")
    for s in segs:
        if 24 <= s["s"] <= 42 or s["e"] >= 50:
            print(f"   {s['s']:6.2f}-{s['e']:6.2f} {s['t'].strip()}")
json.dump(results, open(out, "w"), ensure_ascii=False, indent=1)
