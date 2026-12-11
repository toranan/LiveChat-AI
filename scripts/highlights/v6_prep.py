"""Short #3 v6 cue prep: dedupe gap-fill, restore Latin tokens (ZS, W) from whisper DTW, merge dangling one-word
cues, drop lone interjections, proofread with multiple ASR candidates (profanity kept, no smoothing).

usage (project root, .env sourced): .venv/bin/python v6_prep.py SCRATCH_DIR
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import add_subtitles as ad      # noqa: E402

import anthropic  # noqa: E402

START, END = 7338.76, 7395.75
DUR = END - START
LONE_INTERJECTIONS = {"오", "아", "어", "와", "헉", "음", "엥", "응", "으악"}
LATIN = re.compile(r"[A-Za-z0-9]")


def norm(t):
    return re.sub(r"[^\w]", "", t)


def eff_end(w):
    return min(w["e"], w["s"] + 0.18 * len(norm(w["w"])) + 0.25)


def is_final(w):
    return w["w"].endswith((".", "!", "?"))


def main(sp: Path):
    d = sp / "subs_v4_3"
    out = sp / "subs_v6_3"
    out.mkdir(exist_ok=True)
    words = json.loads((d / "words_gapfill.json").read_text())
    B = json.loads((d / "words_fw.json").read_text())
    G = json.loads((d / "words_gapfill_segments.json").read_text())

    prim = [w for w in words if w.get("src") == "primary"]
    fill = [w for w in words if w.get("src") == "gapfill"]
    # 1) gap-fill word that repeats a nearby primary word = whisper re-reading neighbouring speech
    fill = [w for w in fill if not any(norm(p["w"]) == norm(w["w"]) and abs(p["s"] - w["s"]) < 3.0 for p in prim)]
    merged = sorted([w for w in prim + fill if 0 <= w["s"] < DUR - 0.2], key=lambda w: w["s"])
    # 2) Latin/number tokens the Korean aligner could not time (ZS, W): insert by text position -
    #    right after the A word that matches the token's preceding word in whisper's transcript
    import difflib
    sm = difflib.SequenceMatcher(a=[norm(w["w"]) for w in merged], b=[norm(b["w"]) for b in B], autojunk=False)
    b2a = {}
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                b2a[j1 + k] = i1 + k
    inserts = []
    for j, b in enumerate(B):
        if not LATIN.search(b["w"]) or any(norm(m["w"]) == norm(b["w"]) for m in merged):
            continue
        prev = next((b2a[x] for x in range(j - 1, -1, -1) if x in b2a), None)
        if prev is None:
            continue
        anchor = merged[prev]
        inserts.append((prev, {"w": b["w"], "s": eff_end(anchor) + 0.05, "e": eff_end(anchor) + 0.45, "src": "dtw_latin"}))
        print(f"restored latin token {b['w']!r} after {anchor['w']!r}")
    for prev, tok in sorted(inserts, key=lambda x: -x[0]):
        merged.insert(prev + 1, tok)
    for w in merged:
        w["order"] = w["s"]
    # a lone interjection that is its own sentence ('오!') is not shown
    merged = [w for w in merged if not (norm(w["w"]) in LONE_INTERJECTIONS and is_final(w))]
    (out / "words.json").write_text(json.dumps(merged, ensure_ascii=False))

    # 3) group into cues
    cues, cur = [], []
    for i, w in enumerate(merged):
        cur.append(w)
        nxt = merged[i + 1] if i + 1 < len(merged) else None
        gap = (nxt["order"] - w["order"] - 0.3) if nxt else 9.0
        chars = len(norm(" ".join(x["w"] for x in cur)))
        if nxt is None or gap >= 0.6 or (is_final(w) and (len(cur) >= 2 or gap >= 0.35)) or chars >= 14:
            cues.append(cur)
            cur = []
    # 4) a dangling one-word cue without final punctuation joins the next cue (아니 + 아저씨..., 라인 + 타기?)
    k = 0
    while k < len(cues) - 1:
        c, n = cues[k], cues[k + 1]
        joined = len(norm(" ".join(x["w"] for x in c + n)))
        if len(c) == 1 and not is_final(c[0]) and n[0]["order"] - c[0]["order"] < 3.5 and joined <= 18:
            cues[k] = c + n
            del cues[k + 1]
        else:
            k += 1
    # 5) drop lone interjections ('오!')
    cues = [c for c in cues if not (len(c) == 1 and norm(c[0]["w"]) in LONE_INTERJECTIONS)]

    rows = []
    for c in cues:
        s, e = min(x["s"] for x in c), max(eff_end(x) for x in c)
        alt_b = " ".join(b["w"] for b in B if s - 0.3 <= b["s"] <= e + 0.3)
        alt_g = [g["text"] for g in G if g["s"] < e + 0.3 and g["e"] > s - 0.3]
        rows.append({"start": max(0.0, s - 0.1), "end": e + 0.35, "text": " ".join(x["w"] for x in c).replace(".", ""),
                     "alts": [a for a in [alt_b] + alt_g if a]})

    listing = "\n".join(json.dumps({"i": i, "text": r["text"], "다른_인식_후보": r["alts"]}, ensure_ascii=False)
                        for i, r in enumerate(rows))
    ad.PROOFREAD = ad.PROOFREAD.replace("{cues}", "{cues}").replace(
        "- 한 줄은 자막으로 보기 좋게",
        "- 각 줄의 '다른_인식_후보'는 같은 소리를 다른 방식으로 받아쓴 것이다. text와 후보, 채팅을 비교해 실제로 한 말에 가장 가까운 것을 고른다.\n"
        "- whisper는 비속어를 '진짜/정말'로 순화하는 경향이 있다. 후보나 채팅에 비속어가 있으면 원래 말로 쓴다. '존나'는 'ㅈㄴ'으로 표기.\n"
        "- 단어를 지우지도 더하지도 말 것. 오인식된 단어를 맞는 단어로 바꾸기만 한다(예: '팔도라는'→'팔돌하는'). 문장을 매끄럽게 다듬지 말 것.\n"
        "- 영어/게임 용어(예: ZS, W)는 그대로 둔다.\n"
        "- 게임(FIFA) 해설·중계 음성은 스트리머 말이 아니므로 빈 문자열로.\n"
        "- 한 줄은 자막으로 보기 좋게")
    cut = next(c for c in json.loads((sp / "cut_compare_claude.json").read_text()) if c["label"] == "#3")
    client = anthropic.Anthropic()
    prompt = ad.PROOFREAD.format(what=cut["claude"]["what_happened"],
                                 chat=ad.chat_hints(sp, cut["title_no"], START, END), cues=listing)
    resp = client.beta.messages.create(
        model=ad.MODEL, max_tokens=16000, betas=["server-side-fallback-2026-07-01"],
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": ad.SCHEMA}},
        messages=[{"role": "user", "content": prompt}], extra_body={"fallbacks": "default"})
    if resp.stop_reason == "refusal":
        raise RuntimeError(f"refused: {resp.stop_details}")
    fixed = {c["i"]: c["text"].strip() for c in json.loads(next(b.text for b in resp.content if b.type == "text"))["cues"]}
    if set(fixed) != set(range(len(rows))):
        raise RuntimeError("proofread changed the number of lines")
    texts, usage = [fixed[i] for i in range(len(rows))], resp.usage
    for r, t in zip(rows, texts):
        r["fixed"] = t
    # user-confirmed corrections always win (Claude cannot hear the audio)
    corr_path = sp / "user_corrections_short3.json"
    for corr in (json.loads(corr_path.read_text()) if corr_path.exists() else []):
        for r in rows:
            if r["start"] - 0.5 <= corr["t"] <= r["end"] + 0.5 and corr["match"] in (r["fixed"] + r["text"]):
                print(f"user correction @{corr['t']}: {r['fixed']!r} -> {corr['text']!r}")
                r["fixed"] = corr["text"]
    (out / "cues_pre.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    for r in rows:
        mark = "  " if r["text"] == r["fixed"] else "✎ "
        print(f"{mark}{r['start']:5.1f}  {r['text'][:28]:<30}" + ("" if r["text"] == r["fixed"] else f"→ {r['fixed'] or '(삭제)'}"))
    print(f"proofread tokens in={usage.input_tokens} out={usage.output_tokens}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
