"""Compare a forced aligner's subtitle-line timing against the hand-tuned short #3 cues.

Feeds the known (corrected) text of every cue to the aligner, then takes each cue's start = first word start and
end = last word end, and diffs them against short3_cues_v7.json (s / e). The clip is aligned in two chunks split at a
pause so every aligner gets clips of at most 30 s.

usage: python align_compare.py AUDIO_WAV OUT_JSON [qwen|fusealign|scicom|whisperx|cohere]
  cohere runs only in .venv-cohere (transformers 5); the others in .venv-qwen
  AUDIO_WAV: 16 kHz mono of VOD 214675441 from 7338.76 s, 56.99 s long (same cut as render_from_cues.py)
"""
import json
import re
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_cache  # noqa: E402

HERE = Path(__file__).resolve().parent
SR = 16000
SPLIT = 29.5          # in the pause between "오 다행이다!" (ends 28.36) and "팔돌" (starts 34.67); both chunks < 30 s
SPOKEN = {"ㅈㄴ": "존나"}  # subtitle style -> what was actually said; aligners need the spoken form


def norm(t: str) -> str:
    return re.sub(r"[^\w]", "", t).lower()


def load_cues():
    cues = json.loads((HERE / "short3_cues_v7.json").read_text(encoding="utf-8"))
    corr = json.loads((HERE / "user_corrections_short3.json").read_text(encoding="utf-8"))
    for c in cues:
        c["ref_text"] = c["text"]
        for k in corr:
            if c["s"] - 0.5 <= k["t"] <= c["e"] + 0.5 and k["match"] in c["text"]:
                c["ref_text"] = k["text"]
        spoken = c["ref_text"]
        for a, b in SPOKEN.items():
            spoken = spoken.replace(a, b)
        c["words"] = [w for w in (norm(x) for x in spoken.split()) if w]
    return cues


def assign_items(items, cues_in_chunk):
    """items: [(text, start, end)] in order, possibly sub-word. Map each to its cue by walking the characters."""
    chars, owner = "", []
    for ci, c in cues_in_chunk:
        for w in c["words"]:
            chars += w
            owner += [ci] * len(w)
    pos, out = 0, {}
    for text, s, e in items:
        t = norm(text)
        if not t:
            continue
        k = chars.find(t, pos)
        if k < 0 or k - pos > 6:      # not found nearby: the aligner rewrote it, skip
            continue
        ci = owner[k]
        pos = k + len(t)
        o = out.setdefault(ci, [s, e])
        o[0], o[1] = min(o[0], s), max(o[1], e)
    return out


def run_qwen(chunks):
    import torch
    from qwen_asr import Qwen3ForcedAligner

    fa = Qwen3ForcedAligner.from_pretrained("Qwen/Qwen3-ForcedAligner-0.6B", dtype=torch.bfloat16,
                                            device_map="cuda:0")
    res = []
    for audio, text in chunks:
        r = fa.align(audio=(audio, SR), text=text, language="Korean")[0]
        res.append([(it.text, it.start_time, it.end_time) for it in r.items])
    return res


def run_fusealign(chunks):
    import torch
    from fusealign_hub import load_aligner

    fa = model_cache.get("fusealign", lambda: load_aligner(device="cuda"))
    res = []
    for audio, text in chunks:
        words = fa.align(torch.from_numpy(audio), SR, text)
        res.append([(w.word, w.start, w.end) for w in words if w.placed])
    return res


def _load_scicom():
    import transformers
    from huggingface_hub import snapshot_download

    # The repo's tokenizer files are saved by transformers 5 and do not load in 4.x. The model is Whisper large-v3 with
    # LoRA merged (vocabulary unchanged), so use the original tokenizer; align.py asserts the timestamp token ids.
    class _Tok:
        @staticmethod
        def from_pretrained(_path):
            return transformers.WhisperTokenizerFast.from_pretrained("openai/whisper-large-v3")

    transformers.WhisperTokenizer = _Tok
    path = snapshot_download("Scicom-intl/Where-Words-Begin-and-End-Whisper-Large-V3")
    sys.path.insert(0, path)
    from align import ForcedAligner

    return ForcedAligner(path, device="cuda")


def run_scicom(chunks):
    fa = model_cache.get("scicom", _load_scicom, big=True)
    res = []
    for audio, text in chunks:
        res.append([(w["word"], w["start"], w["end"]) for w in fa.align(audio, text, language="ko")])
    return res


def run_whisperx(chunks):
    """The current pipeline's aligner: WhisperX's wav2vec2 CTC alignment (kresnik/wav2vec2-large-xlsr-korean).
    One segment per chunk, like the other backends (no Whisper segment times to lean on)."""
    import whisperx

    model, meta = whisperx.load_align_model(language_code="ko", device="cuda")
    res = []
    for audio, text in chunks:
        seg = [{"start": 0.0, "end": len(audio) / SR, "text": text}]
        out = whisperx.align(seg, model, meta, audio, "cuda", return_char_alignments=False)
        res.append([(w["word"], w["start"], w["end"]) for s in out["segments"] for w in s.get("words", [])
                    if "start" in w])
    return res


def run_cohere(chunks):
    """Cohere Transcribe 2 as a forced aligner (needs transformers >= 5.27, i.e. the .venv-cohere env)."""
    import torch
    from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

    mid = "CohereLabs/cohere-transcribe-2.0"
    proc = AutoProcessor.from_pretrained(mid)
    # use_kernels=False: transformers 5 would load hub kernels (liger) that need triton, which Windows lacks
    model = AutoModelForSpeechSeq2Seq.from_pretrained(mid, device_map="cuda", use_kernels=False)
    res = []
    for audio, text in chunks:
        inputs = proc.apply_transcription_request(audio, language="ko").to(model.device, dtype=model.dtype)
        with torch.inference_mode():
            enc = model.model.encoder(inputs["input_features"], attention_mask=inputs["attention_mask"],
                                      output_hidden_states=True)
            logits = model.get_alignment_logits(enc, inputs["input_features"], inputs["attention_mask"])
        ts = proc.align_word_timestamps(text, logits, inputs["attention_mask"], language="ko",
                                        audio_chunk_index=inputs["audio_chunk_index"])
        if ts.get("unaligned_words"):
            print("unaligned:", ts["unaligned_words"], ts.get("alignment_error"))
        res.append([(w["text"], w["timestamp"][0], w["timestamp"][1]) for w in ts["chunks"]])
    return res


BACKENDS = {"qwen": run_qwen, "fusealign": run_fusealign, "scicom": run_scicom, "whisperx": run_whisperx,
            "cohere": run_cohere}


def main(wav_path: str, out_path: str, backend: str = "qwen"):
    audio, sr = sf.read(wav_path, dtype="float32")
    assert sr == SR and audio.ndim == 1, "need 16 kHz mono"
    cues = load_cues()
    parts = []
    for lo, hi in ((0.0, SPLIT), (SPLIT, len(audio) / SR)):
        idx = [(i, c) for i, c in enumerate(cues) if lo <= c["s"] < hi]
        text = " ".join(w for _, c in idx for w in c["words"])
        parts.append((lo, idx, audio[int(lo * SR):int(hi * SR)], text))

    raw = BACKENDS[backend]([(a, t) for _, _, a, t in parts])

    rows = []
    for (lo, idx, _, _), items in zip(parts, raw):
        got = assign_items([(t, s + lo, e + lo) for t, s, e in items], idx)
        for i, c in idx:
            s, e = got.get(i, (None, None))
            rows.append({"i": i, "text": c["ref_text"], "ref_s": round(c["s"], 2), "ref_e": round(c["e"], 2),
                         "s": s, "e": e,
                         "ds": None if s is None else round(s - c["s"], 2),
                         "de": None if e is None else round(e - c["e"], 2)})

    print(f"{'ref_s':>6} {backend+'_s':>7} {'diff':>6} | {'ref_e':>6} {backend+'_e':>7} {'diff':>6}  text")
    for r in rows:
        if r["s"] is None:
            print(f"{r['ref_s']:6.2f} {'-':>7} {'-':>6} | {r['ref_e']:6.2f} {'-':>7} {'-':>6}  {r['text']}  (not placed)")
            continue
        flag = "  <--" if max(abs(r["ds"]), abs(r["de"])) > 0.3 else ""
        print(f"{r['ref_s']:6.2f} {r['s']:7.2f} {r['ds']:+6.2f} | {r['ref_e']:6.2f} {r['e']:7.2f} {r['de']:+6.2f}"
              f"  {r['text']}{flag}")
    ds = np.array([abs(r["ds"]) for r in rows if r["ds"] is not None])
    de = np.array([abs(r["de"]) for r in rows if r["de"] is not None])
    summary = {"backend": backend, "placed": int(len(ds)), "cues": len(rows),
               "start_mae": round(float(ds.mean()), 3), "end_mae": round(float(de.mean()), 3),
               "start_over_0.3s": int((ds > 0.3).sum()), "end_over_0.3s": int((de > 0.3).sum())}
    print(json.dumps(summary, ensure_ascii=False))
    Path(out_path).write_text(json.dumps({"summary": summary, "rows": rows, "raw": raw}, ensure_ascii=False, indent=1),
                              encoding="utf-8")


if __name__ == "__main__":
    main(*sys.argv[1:4])
