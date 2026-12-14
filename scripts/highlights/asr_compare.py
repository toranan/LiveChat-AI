"""Compare speech-to-text models on short #3 against its confirmed subtitle text (character error rate).

Reference text = short3_cues_v7.json with the user's confirmed corrections (user_corrections_short3.json), in spoken
form (ㅈㄴ -> 존나). The v7 text was proofread by Claude, so it is close to, not exactly, the truth. The clip is cut
into the same two chunks as align_compare.py (both under 30 s) so every model sees identical input.

CER is computed with spaces and punctuation removed (Korean spacing is inconsistent) and Latin lower-cased.

usage: python asr_compare.py AUDIO_WAV OUT_JSON whisper_large_v3|buzzasr|cohere
"""
import json
import sys
from pathlib import Path

import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from align_compare import SPLIT, SR, load_cues, norm  # noqa: E402
import model_cache  # noqa: E402


def cer(ref: str, hyp: str) -> tuple[float, int, int]:
    r, h = norm(ref), norm(hyp)
    prev = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        cur = [i] + [0] * len(h)
        for j in range(1, len(h) + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r[i - 1] != h[j - 1]))
        prev = cur
    return prev[-1] / max(1, len(r)), prev[-1], len(r)


def run_whisper(chunks, model_id):
    import torch
    from transformers import WhisperForConditionalGeneration, WhisperProcessor

    def load():
        return (WhisperProcessor.from_pretrained(model_id),
                WhisperForConditionalGeneration.from_pretrained(model_id, torch_dtype=torch.float16).to("cuda").eval())
    proc, model = model_cache.get(model_id, load, big=True)
    out = []
    for audio in chunks:
        feats = proc(audio, sampling_rate=SR, return_tensors="pt").input_features.to("cuda", torch.float16)
        kw = {} if model_id.startswith("BuzzASR") else {"language": "ko", "task": "transcribe"}
        ids = model.generate(feats, num_beams=5, **kw)
        out.append(proc.batch_decode(ids, skip_special_tokens=True)[0].strip())
    return out


def run_cohere(chunks):
    from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

    mid = "CohereLabs/cohere-transcribe-2.0"
    proc = AutoProcessor.from_pretrained(mid)
    # use_kernels=False: transformers 5 would load hub kernels (liger) that need triton, which Windows lacks
    model = AutoModelForSpeechSeq2Seq.from_pretrained(mid, device_map="cuda", use_kernels=False)
    out = []
    for audio in chunks:
        inputs = proc.apply_transcription_request(audio, language="ko").to(model.device, dtype=model.dtype)
        ids = model.generate(**inputs)
        out.append(proc.decode(ids, skip_special_tokens=True, audio_chunk_index=inputs["audio_chunk_index"])[0].strip())
    return out


BACKENDS = {
    "whisper_large_v3": lambda c: run_whisper(c, "openai/whisper-large-v3"),
    "whisper_turbo": lambda c: run_whisper(c, "openai/whisper-large-v3-turbo"),
    "buzzasr": lambda c: run_whisper(c, "BuzzASR/korean"),
    "cohere": run_cohere,
}


def main(wav_path: str, out_path: str, backend: str):
    audio, sr = sf.read(wav_path, dtype="float32")
    assert sr == SR and audio.ndim == 1, "need 16 kHz mono"
    cues = load_cues()
    refs, chunks = [], []
    for lo, hi in ((0.0, SPLIT), (SPLIT, len(audio) / SR)):
        refs.append(" ".join(" ".join(c["words"]) for c in cues if lo <= c["s"] < hi))
        chunks.append(audio[int(lo * SR):int(hi * SR)])

    hyps = BACKENDS[backend](chunks)

    errs = tot = 0
    for k, (r, h) in enumerate(zip(refs, hyps)):
        rate, e, n = cer(r, h)
        errs, tot = errs + e, tot + n
        print(f"--- chunk {k + 1}  CER {rate:.1%}\n  정답: {r}\n  {backend}: {h}")
    summary = {"backend": backend, "cer": round(errs / tot, 4), "errors": errs, "ref_chars": tot}
    print(json.dumps(summary, ensure_ascii=False))
    Path(out_path).write_text(json.dumps({"summary": summary, "refs": refs, "hyps": hyps}, ensure_ascii=False,
                                         indent=1), encoding="utf-8")


if __name__ == "__main__":
    main(*sys.argv[1:4])
