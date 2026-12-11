"""Dump whisperx word timings (default VAD, large-v3-turbo, ko) for each input clip.

usage: .venv-whisperx/bin/python whisper_words.py CLIP [CLIP ...]   -> writes <clip>.words.json next to each clip
"""
import json
import sys
from pathlib import Path

import whisperx

align_model, meta = whisperx.load_align_model(language_code="ko", device="cpu")
model = whisperx.load_model("large-v3-turbo", "cpu", compute_type="int8", language="ko")
for src in sys.argv[1:]:
    out = Path(src).with_suffix(".words.json")
    if out.exists():
        continue
    audio = whisperx.load_audio(src)
    res = model.transcribe(audio, batch_size=8, language="ko")
    aligned = whisperx.align(res["segments"], align_model, meta, audio, "cpu", return_char_alignments=False)
    words = [{"w": w["word"].strip(), "s": w["start"], "e": w["end"]}
             for seg in aligned["segments"] for w in seg.get("words", [])
             if w.get("start") is not None and w.get("end") is not None and w["word"].strip()]
    out.write_text(json.dumps(words, ensure_ascii=False))
    print(f"{Path(src).name}: words={len(words)}")
