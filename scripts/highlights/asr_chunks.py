"""Transcribe audio chunks with one ASR backend from asr_compare.py (runs in .venv-qwen).

Used for second opinions next to Cohere Transcribe 2: Whisper variants loop and drop speech on noisy multi-speaker
clips, but they sometimes catch a word Cohere misheard.

usage: python asr_chunks.py BACKEND OUT_JSON WAV [WAV ...]
  BACKEND: whisper_large_v3 | whisper_turbo | buzzasr   (each WAV at most 30 s)
  OUT_JSON: {wav_file_name: transcript}
"""
import json
import sys
from pathlib import Path

import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from asr_compare import BACKENDS  # noqa: E402


def main(backend, out_path, *wavs):
    audios = [sf.read(w, dtype="float32")[0] for w in wavs]
    hyps = BACKENDS[backend](audios)
    out = {Path(w).name: h for w, h in zip(wavs, hyps)}
    Path(out_path).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    for n, h in out.items():
        print(f"{n}: {h}")


if __name__ == "__main__":
    main(*sys.argv[1:])
