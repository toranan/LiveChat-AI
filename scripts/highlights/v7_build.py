"""Short #3 v7: resolve each WORD's time first (aligner vs whisper DTW), then group cues. Reuses v6 proofread text.

usage: python3 v7_build.py SCRATCH_DIR
"""
import difflib
import json
import re
import sys
from pathlib import Path

DUR = 7395.75 - 7338.76
APPROVED_FROM = 30.0   # user approved v5 timing after this point; only fix the front


def norm(t):
    return re.sub(r"[^\w]", "", t)


def is_final(w):
    return w["w"].endswith((".", "!", "?"))


def main(sp: Path):
    A = json.loads((sp / "subs_v6_3" / "words.json").read_text())
    B = json.loads((sp / "subs_v4_3" / "words_fw.json").read_text())
    pre = json.loads((sp / "subs_v6_3" / "cues_pre.json").read_text())
    fixed_by_raw = {r["text"]: r["fixed"] for r in pre}

    sm = difflib.SequenceMatcher(a=[norm(w["w"]) for w in A], b=[norm(b["w"]) for b in B], autojunk=False)
    match = {}
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                match[i1 + k] = (j1 + k, i2 - i1)   # B index, length of the equal block

    # 1) choose a start time per word
    for i, w in enumerate(A):
        w["t"], w["why"] = w["s"], "aligner"
        if w.get("src") == "dtw_latin":
            w["why"] = "dtw(latin)"
        if i in match:
            j, block = match[i]
            if abs(w["s"] - B[j]["s"]) > 0.4 and block >= 2 and w.get("src") == "primary" and w["s"] < APPROVED_FROM:
                w["t"], w["why"] = B[j]["s"], f"whisper (aligner {w['s']:.2f})"
    # latin tokens: take whisper DTW time of the same token
    for w in A:
        if w.get("src") == "dtw_latin":
            b = next((b for b in B if norm(b["w"]) == norm(w["w"])), None)
            if b:
                w["t"] = b["s"]
    # 2) a word with no whisper match that sits far before the next word of its sentence -> pull it forward
    for i in range(len(A) - 2, -1, -1):
        w, n = A[i], A[i + 1]
        if i not in match and w.get("src") == "primary" and not is_final(w) and n["t"] - w["t"] > 1.5 and w["s"] < APPROVED_FROM:
            w["t"], w["why"] = n["t"] - 0.15 - 0.12 * len(norm(w["w"])), "pulled to next word"
    A.sort(key=lambda w: w["t"])
    for k, w in enumerate(A):
        nxt = A[k + 1]["t"] if k + 1 < len(A) else DUR
        w["dur"] = max(0.15, min(0.18 * len(norm(w["w"])) + 0.25, nxt - w["t"] - 0.02))

    # 3) group into cues on the resolved times
    cues, cur = [], []
    for k, w in enumerate(A):
        cur.append(w)
        n = A[k + 1] if k + 1 < len(A) else None
        gap = (n["t"] - (w["t"] + w["dur"])) if n else 9.0
        chars = len(norm(" ".join(x["w"] for x in cur)))
        if n is None or gap >= 1.0 or (is_final(w) and (len(cur) >= 2 or gap >= 0.35)) or chars >= 14:
            cues.append(cur)
            cur = []

    rows = []
    for c in cues:
        raw = " ".join(x["w"] for x in c).replace(".", "")
        fixed = fixed_by_raw.get(raw)
        if fixed is None:   # regrouped line: reuse proofread text of the old line that contained these words
            old = next((r for r in pre if raw in r["text"] or r["text"] in raw), None)
            fixed = raw if old is None or old["fixed"] == "" and raw not in old["text"] else (old["fixed"] if old["text"] == raw else raw)
            if old is not None and old["fixed"] == "":
                fixed = ""
        s = c[0]["t"]
        e = c[-1]["t"] + c[-1]["dur"]
        rows.append({"raw": raw, "fixed": fixed, "s": s, "e": e})
    for k, r in enumerate(rows):
        r["start"] = max(0.0, r["s"] - 0.1)
    for k, r in enumerate(rows):
        limit = rows[k + 1]["start"] - 0.05 if k + 1 < len(rows) else DUR
        r["end"] = max(min(max(r["e"] + 0.35, r["start"] + 0.6), limit), r["start"] + 0.2)
    rows = [r for r in rows if r["fixed"]]
    (sp / "subs_v6_3" / "cues_v7.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))

    print("word timing decisions (first 30s):")
    for w in A:
        if w["t"] < 30 and w["why"] != "aligner":
            print(f"   {w['w']:<10} {w['t']:6.2f}  {w['why']}")
    print("cues:")
    for r in rows:
        print(f"   {r['start']:5.2f}-{r['end']:5.2f}  {r['fixed']}" + ("" if r["fixed"] == r["raw"] else f"   (raw: {r['raw']})"))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
