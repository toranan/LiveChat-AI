"""Turn aligned words into subtitle cue times; where aligners disagree, take the median start.

Each cue has "display" (subtitle text, may be "" for speech we do not subtitle) and "spoken" (what was said, fed to
the aligners). The primary aligner's words are assigned to cues in order by word count; a cue's speech span is its
first word's start to its last word's end. Check aligners are matched word by word, and a cue start needs two
aligners to agree (within FLAG seconds):
  - the primary agrees with any check aligner          -> keep the primary's start
  - else two check aligners agree with each other       -> median of all starts (the primary was the odd one out)
  - else (no two agree, or only one check aligner)      -> keep the primary's start and flag it for a human
Check aligners run on chunks and shift when the chunk boundaries move, so a plain median of three can follow two
check aligners that are wrong in different directions; requiring agreement avoids that.
Display times: start 0.1 s early, end held up to 0.3 s (never into the next cue), at least 0.6 s on screen.

usage: python cue_timing.py CUES_JSON PRIMARY_WORDS_JSON OUT_JSON [OFFSETS_JSON CHECK_WORDS_JSON ...]
  PRIMARY_WORDS_JSON: cohere_words.py output ({"words": [{"w","s","e"}]}) on the whole short
  CHECK_WORDS_JSON:   run_align_clips-style {chunk: [{"w","s","e"}]}; OFFSETS_JSON {chunk: offset_seconds}
"""
import difflib
import json
import re
import statistics
import sys
from pathlib import Path

LEAD, HOLD, MIN_ON, GAP = 0.1, 0.3, 0.6, 0.05
FLAG = 0.3  # seconds of start disagreement that marks a cue


def norm(t: str) -> str:
    return re.sub(r"[^\w]", "", t).lower()


def first_word_starts(cues, check_words):
    """For each cue, the check aligner's start of the cue's first word (None if that word was not matched)."""
    mine = [(ci, wi, w) for ci, c in enumerate(cues) for wi, w in enumerate(c["words"])]
    sm = difflib.SequenceMatcher(a=[norm(w["w"]) for _, _, w in mine], b=[norm(w["w"]) for w in check_words],
                                 autojunk=False)
    starts = [None] * len(cues)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for d in range(i2 - i1):
                ci, wi, _ = mine[i1 + d]
                if wi == 0:
                    starts[ci] = check_words[j1 + d]["s"]
    return starts


def main(cues_path, primary_path, out_path, offsets_path=None, *check_paths):
    cues = json.loads(Path(cues_path).read_text(encoding="utf-8"))
    words = json.loads(Path(primary_path).read_text(encoding="utf-8"))["words"]
    n_spoken = sum(len(c["spoken"].split()) for c in cues)
    if len(words) != n_spoken:
        raise SystemExit(f"primary aligner returned {len(words)} words for {n_spoken} spoken words")

    k = 0
    for c in cues:
        n = len(c["spoken"].split())
        c["words"] = words[k:k + n]
        c["s"], c["e"] = c["words"][0]["s"], c["words"][-1]["e"]
        k += n

    checks = []
    if offsets_path:
        offs = json.loads(Path(offsets_path).read_text(encoding="utf-8"))
        for p in check_paths:
            chk = json.loads(Path(p).read_text(encoding="utf-8"))
            flat = [dict(w, s=w["s"] + offs[ch], e=w["e"] + offs[ch]) for ch in chk for w in chk[ch]]
            checks.append(first_word_starts(cues, flat))
    for ci, c in enumerate(cues):
        others = [ch[ci] for ch in checks]
        known = [o for o in others if o is not None]
        c["check_starts"], c["voted"], c["flag"] = others, False, False
        if not checks or any(abs(o - c["s"]) <= FLAG for o in known):
            continue
        if any(abs(a - b) <= FLAG for i, a in enumerate(known) for b in known[i + 1:]):
            c["s"] = statistics.median([c["s"]] + known)
            c["voted"] = True
        else:
            c["flag"] = True

    shown = [c for c in cues if c["display"]]
    for i, c in enumerate(shown):
        nxt = shown[i + 1]["s"] - LEAD if i + 1 < len(shown) else c["e"] + HOLD
        c["start"] = round(max(0.0, c["s"] - LEAD), 3)
        c["end"] = round(min(max(c["e"] + HOLD, c["start"] + MIN_ON), nxt - GAP), 3)

    out = [{"start": c["start"], "end": c["end"], "fixed": c["display"], "s": round(c["s"], 3), "e": c["e"],
            "check_starts": c["check_starts"], "voted": c["voted"], "flag": c["flag"]} for c in shown]
    Path(out_path).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    for c in out:
        mark = "  <-- 확인 필요" if c["flag"] else ("  (Cohere만 달라서 2:1로 수정)" if c["voted"] else "")
        print(f"{c['start']:6.2f}-{c['end']:6.2f}  {c['fixed']}{mark}")


if __name__ == "__main__":
    main(*sys.argv[1:])
