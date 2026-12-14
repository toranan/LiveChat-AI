"""Force-align known text on audio chunks with one aligner from align_compare.py (runs in .venv-qwen).

usage: python align_chunks.py BACKEND PARTS_JSON OUT_JSON
  PARTS_JSON: {wav_file_name: transcript}, wav files next to PARTS_JSON, each at most 29.5 s (Scicom's limit is 30 s)
  OUT_JSON:   {wav_file_name: [{"w", "s", "e"}]}, times inside each chunk
Punctuation is stripped so every aligner gets the same word list.
"""
import json
import sys
from pathlib import Path

import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from align_compare import BACKENDS, norm  # noqa: E402


def main(backend, parts_path, out_path):
    parts_path = Path(parts_path)
    texts = json.loads(parts_path.read_text(encoding="utf-8"))
    names = list(texts)
    pairs = []
    for n in names:
        words = [w for w in (norm(x) for x in texts[n].split()) if w]
        pairs.append((sf.read(parts_path.parent / n, dtype="float32")[0], " ".join(words)))
    res = BACKENDS[backend](pairs)
    out = {n: [{"w": norm(t), "s": round(float(s), 3), "e": round(float(e), 3)} for t, s, e in items if norm(t)]
           for n, items in zip(names, res)}
    Path(out_path).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(backend, {n: len(v) for n, v in out.items()})


if __name__ == "__main__":
    main(*sys.argv[1:4])
