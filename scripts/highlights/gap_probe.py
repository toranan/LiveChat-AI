"""Why is 29-38s of short #3 empty? Check VAD (pyannote, silero) and transcribe the gap alone without VAD.

usage: .venv-whisperx/bin/python gap_probe.py SHORT.mp4 G0 G1
"""
import sys

import numpy as np
import torch
import whisperx
from faster_whisper import WhisperModel
from whisperx.vads import Pyannote

SR = 16000
src, G0, G1 = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])
audio = whisperx.load_audio(src)

# 1) pyannote speech probability per second around the gap
pv = Pyannote(torch.device("cpu"), token=None, vad_onset=0.5, vad_offset=0.363)
scores = pv({"waveform": Pyannote.preprocess_audio(audio), "sample_rate": SR})
data = np.asarray(scores.data).reshape(len(scores.data), -1)[:, 0]
sw = scores.sliding_window
times = np.array([sw[i].middle for i in range(len(data))])
print("pyannote speech prob per second (onset 0.5 = speech):")
row = []
for t in range(int(G0) - 3, int(G1) + 2):
    m = data[(times >= t) & (times < t + 1)]
    row.append(f"{t}s:{m.mean():.2f}" if len(m) else f"{t}s:-")
print("  " + "  ".join(row))

# 2) silero VAD speech timestamps in the same range
try:
    from whisperx.vads import Silero
    sv = Silero(vad_onset=0.5, chunk_size=30)
    segs = sv({"waveform": torch.from_numpy(audio), "sample_rate": SR})
    print("silero speech (onset 0.5):", [(round(s.start, 1), round(s.end, 1)) for s in segs if s.end >= G0 - 3 and s.start <= G1 + 2])
    sv2 = Silero(vad_onset=0.3, chunk_size=30)
    segs = sv2({"waveform": torch.from_numpy(audio), "sample_rate": SR})
    print("silero speech (onset 0.3):", [(round(s.start, 1), round(s.end, 1)) for s in segs if s.end >= G0 - 3 and s.start <= G1 + 2])
except Exception as exc:  # network / hub issues
    print("silero skipped:", type(exc).__name__, exc)

# 3) the gap alone, no VAD, with name/word hints, no-speech filter off
model = WhisperModel("large-v3-turbo", device="cpu", compute_type="int8")
clip = audio[int((G0 - 1.0) * SR): int((G1 + 0.5) * SR)]
hint = "김민교 방송. 아저씨, 한 골, 팔돌, 공방 아재, 세리머니, 골, 들어갔다."
for name, kw in (
    ("plain", {}),
    ("hint+no_speech_off", {"initial_prompt": hint, "no_speech_threshold": None, "log_prob_threshold": None}),
):
    segs, _ = model.transcribe(clip, language="ko", vad_filter=False, word_timestamps=True,
                               condition_on_previous_text=False, beam_size=5, **kw)
    print(f"gap-only [{name}]:")
    for s in segs:
        print(f"   {s.start + G0 - 1.0:6.2f}-{s.end + G0 - 1.0:6.2f}  {s.text.strip()}   (no_speech={s.no_speech_prob:.2f}, avg_logprob={s.avg_logprob:.2f})")
