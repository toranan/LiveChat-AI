"""whisperx with silero VAD + scene hint prompt, then wav2vec2 word alignment.

usage: .venv-whisperx/bin/python whisper_words_v4.py INPUT OUT_JSON "HINT"
"""
import json
import sys

import whisperx

src, out, hint = sys.argv[1], sys.argv[2], sys.argv[3]
audio = whisperx.load_audio(src)
model = whisperx.load_model(
    "large-v3-turbo", "cpu", compute_type="int8", language="ko",
    vad_method="silero", vad_options={"vad_onset": 0.5, "vad_offset": 0.363},
    asr_options={"initial_prompt": hint},
)
res = model.transcribe(audio, batch_size=8, language="ko")
align_model, meta = whisperx.load_align_model(language_code="ko", device="cpu")
aligned = whisperx.align(res["segments"], align_model, meta, audio, "cpu", return_char_alignments=False)
words = [{"w": w["word"].strip(), "s": w["start"], "e": w["end"]}
         for seg in aligned["segments"] for w in seg.get("words", [])
         if w.get("start") is not None and w.get("end") is not None and w["word"].strip()]
json.dump(words, open(out, "w"), ensure_ascii=False)
for seg in aligned["segments"]:
    print(f"{seg['start']:6.2f}-{seg['end']:6.2f}  {seg['text'].strip()}")
