"""Fetch SOOP VOD chat replay and find laughter peaks across one or more VODs (prototype).

usage: vod_laugh_peaks.py CACHE_DIR VIEW_JSON [VIEW_JSON ...]
"""
import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36")
CHAT_RE = re.compile(r"<chat>.*?<m><!\[CDATA\[(.*?)\]\]></m>.*?<u>(.*?)</u>.*?<t>([\d.]+)</t>.*?</chat>", re.S)
LAUGH_WORDS = ("ㅋㅋ", "ㅎㅎ", "웃기", "웃겨", "개웃", "레전드", "ㅁㅊ", "미쳤")
# Explicit "this is funny" statements (개웃기네, ㅈㄴ웃기네, 웃겨, 웃김, 웃겼다, 웃참 ...).
# Deliberately excludes 아웃 / 샤라웃 / 웃고있다 / 웃는다.
FUNNY_RE = re.compile(r"웃(기|겨|김|겼|겻|참)")
# 레전드 is also a strong moment signal (user-confirmed 2026-12-07); ㄹㅈㄷ is its common abbreviation.
LEGEND_RE = re.compile(r"레전드|ㄹㅈㄷ")
STRONG_FUNNY_USERS = 3  # distinct users saying 웃기네/레전드 inside the ㅋㅋ flood -> strong moment
BIN = 5          # seconds per bin
WIN = 4          # bins per scoring window (20s)
BASE_HALF = 60   # bins on each side for local baseline (5 min)
MIN_LAUGH = 15   # minimum laughter messages in the window
LEAD_SEC = 20    # chat lags the scene; start the clip this much earlier
TAIL_SEC = 25


def is_laugh(msg: str) -> bool:
    return any(w in msg for w in LAUGH_WORDS) or (msg.count("ㅋ") + msg.count("ㅎ")) >= 2


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://vod.sooplive.co.kr/"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", errors="replace")


def fmt(sec: float) -> str:
    s = int(sec)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def load_vod_chat(view: dict, cache: Path) -> tuple[list, float]:
    msgs, offset = [], 0.0
    for f in view["files"]:
        dur = f["duration"] / 1000.0
        part_cache = cache / f"{f['file_info_key']}.json"
        if part_cache.exists():
            part = json.loads(part_cache.read_text(encoding="utf-8"))
        else:
            part = []
            for start in range(0, int(dur) + 300, 300):
                try:
                    x = fetch(f"{f['chat']}&startTime={start}")
                except urllib.error.HTTPError as exc:
                    # past the part's end the server answers 404, or (since Dec 2026) 500
                    if exc.code == 404 or (exc.code >= 500 and start >= dur - 300):
                        break
                    raise
                part += [(float(t), u, m) for m, u, t in CHAT_RE.findall(x)]
                time.sleep(0.2)
            part_cache.write_text(json.dumps(part, ensure_ascii=False), encoding="utf-8")
        msgs += [(offset + t, u, m) for t, u, m in part]
        offset += dur
    msgs.sort()
    return msgs, offset


def candidates(title_no: int, title: str, msgs: list, total: float) -> list[dict]:
    nb = int(total // BIN) + 1
    allc, lc = [0] * nb, [0] * nb
    for t, _, m in msgs:
        b = min(int(t // BIN), nb - 1)
        allc[b] += 1
        lc[b] += is_laugh(m)
    out = []
    for i in range(max(0, nb - WIN)):
        l, a = sum(lc[i:i + WIN]), sum(allc[i:i + WIN])
        if l < MIN_LAUGH:
            continue
        lo, hi = max(0, i - BASE_HALF), min(nb, i + BASE_HALF)
        base = sum(lc[lo:hi]) / max(1, hi - lo) * WIN
        ratio = l / max(1, a)
        out.append({"score": (l - base) * ratio, "title_no": title_no, "title": title,
                    "burst": i * BIN, "laugh": l, "all": a, "base": base, "msgs": msgs})
    return out


def rank(pool: list[dict], top: int = 20) -> list[dict]:
    """Pick the top non-overlapping candidates and mark STRONG ones (3+ users saying 웃기네/레전드)."""
    picked = []
    for c in sorted(pool, key=lambda c: c["score"], reverse=True):
        if any(p["title_no"] == c["title_no"] and abs(p["burst"] - c["burst"]) < 120 for p in picked):
            continue
        picked.append(c)
        if len(picked) == top:
            break

    for c in picked:
        near = [(u, m) for t, u, m in c["msgs"] if c["burst"] - 10 <= t < c["burst"] + 30]
        funny = {u for u, m in near if FUNNY_RE.search(m)}
        legend = {u for u, m in near if LEGEND_RE.search(m)}
        c["funny_n"], c["legend_n"] = len(funny), len(legend)
        c["funny_users"] = len(funny | legend)
        c["funny_lines"] = [m.strip() for u, m in near if FUNNY_RE.search(m) or LEGEND_RE.search(m)]
        c["strong"] = c["funny_users"] >= STRONG_FUNNY_USERS

    picked.sort(key=lambda c: (c["strong"], c["score"]), reverse=True)
    for c in picked:
        c["start"], c["end"] = max(0, c["burst"] - LEAD_SEC), c["burst"] + TAIL_SEC
    return picked


def main(cache: Path, view_paths: list[Path]) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    pool = []
    for vp in view_paths:
        view = json.loads(vp.read_text(encoding="utf-8"))["data"]
        msgs, total = load_vod_chat(view, cache)
        print(f"{view['title_no']}  chat={len(msgs):>6}  length={fmt(total)}  {view.get('full_title', '')[:40]}")
        pool += candidates(view["title_no"], view.get("full_title", ""), msgs, total)

    report(rank(pool))


def report(picked: list[dict]) -> None:
    print(f"\nTop laughter moments of the day: STRONG = ㅋㅋ flood + {STRONG_FUNNY_USERS}+ users saying 웃기네")
    for n, c in enumerate(picked, 1):
        s, e = c["start"], c["end"]
        window = [m.strip() for t, _, m in c["msgs"] if c["burst"] <= t < c["burst"] + 20]
        context = [m for m in window if not is_laugh(m)]
        top = Counter(window).most_common(3)
        tag = "STRONG" if c["strong"] else "weak  "
        print(f"\n#{n} {tag} [{c['title_no']}] {fmt(s)} ~ {fmt(e)}   laugh {c['laugh']}/{c['all']} in 20s (usual ~{c['base']:.0f})   users: 웃기네={c['funny_n']} 레전드={c['legend_n']} total={c['funny_users']}")
        if c["funny_lines"]:
            print("   funny lines:", " / ".join(x[:25] for x in c["funny_lines"][:6]))
        print(f"   link: https://vod.sooplive.co.kr/player/{c['title_no']}?change_second={int(s)}")
        print("   most repeated:", " | ".join(f"{m[:20]}×{k}" for m, k in top))
        print("   context:", " / ".join(x[:30] for x in context[:8]))


if __name__ == "__main__":
    main(Path(sys.argv[1]), [Path(p) for p in sys.argv[2:]])
