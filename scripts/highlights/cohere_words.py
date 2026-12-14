"""Cohere Transcribe 2: transcribe with word timestamps, or force-align a confirmed transcript.

Runs in .venv-cohere (transformers >= 5.27, Python 3.11+). Audio of any length (the processor splits > 35 s at
quiet points and the word times come back on the full clip's timeline).

usage:
  python cohere_words.py transcribe AUDIO_WAV OUT_JSON
  python cohere_words.py align AUDIO_WAV TEXT_FILE OUT_JSON
OUT_JSON: {"text": str, "words": [{"w": str, "s": float, "e": float}], "unaligned": [...]}
"""
import json
import sys
from pathlib import Path

import soundfile as sf
import torch
from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_cache  # noqa: E402

MODEL_ID = "CohereLabs/cohere-transcribe-2.0"
LANG = "ko"
SR = 16000


def _load():
    proc = AutoProcessor.from_pretrained(MODEL_ID)
    # use_kernels=False: transformers 5 would load hub kernels (liger) that need triton, which Windows lacks
    model = AutoModelForSpeechSeq2Seq.from_pretrained(MODEL_ID, device_map="cuda", use_kernels=False)
    return proc, model


def load():
    """Loaded once per process; model_worker.py keeps the process alive between jobs."""
    return model_cache.get("cohere", _load)


def words_of(ts) -> list[dict]:
    return [{"w": c["text"], "s": round(float(c["timestamp"][0]), 3), "e": round(float(c["timestamp"][1]), 3)}
            for c in ts["chunks"]]


def transcribe(audio):
    proc, model = load()
    inputs = proc.apply_transcription_request(audio, language=LANG).to(model.device, dtype=model.dtype)
    out = model.generate(**inputs, return_alignment_logits=True)
    text = proc.decode(out.sequences, skip_special_tokens=True, audio_chunk_index=inputs["audio_chunk_index"])
    ts = proc.align_word_timestamps(text, out.alignment_logits, inputs["attention_mask"], language=LANG,
                                    audio_chunk_index=inputs["audio_chunk_index"])
    return {"text": text[0], "words": words_of(ts[0]), "unaligned": ts[0].get("unaligned_words", [])}


def align(audio, text: str):
    proc, model = load()
    inputs = proc.apply_transcription_request(audio, language=LANG).to(model.device, dtype=model.dtype)
    with torch.inference_mode():
        enc = model.model.encoder(inputs["input_features"], attention_mask=inputs["attention_mask"],
                                  output_hidden_states=True)
        logits = model.get_alignment_logits(enc, inputs["input_features"], inputs["attention_mask"])
    ts = proc.align_word_timestamps(text, logits, inputs["attention_mask"], language=LANG,
                                    audio_chunk_index=inputs["audio_chunk_index"])
    return {"text": text, "words": words_of(ts), "unaligned": ts.get("unaligned_words", [])}


def main(argv):
    mode, wav = argv[0], argv[1]
    audio, sr = sf.read(wav, dtype="float32")
    assert sr == SR and audio.ndim == 1, "need 16 kHz mono"
    if mode == "transcribe":
        res, out = transcribe(audio), argv[2]
    elif mode == "align":
        res, out = align(audio, Path(argv[2]).read_text(encoding="utf-8").strip()), argv[3]
    else:
        raise SystemExit(__doc__)
    Path(out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    if res["unaligned"]:
        print("unaligned:", res["unaligned"])
    print(f"{len(res['words'])} words -> {out}")


if __name__ == "__main__":
    main(sys.argv[1:])
