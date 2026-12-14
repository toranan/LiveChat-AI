"""Render collected kicks/mutes as a readable review page: what the user said and what the room was saying.

usage: python scripts/moderation/review_kicks.py BJ_ID [BROAD_NO] [--context-sec 20]
  -> data/live/BJ_ID/BROAD_NO/kicks_review.md   (latest broadcast when BROAD_NO is omitted)
"""
import argparse
import json
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def hms(t: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(t))


def base_id(uid: str) -> str:
    """A viewer logged in more than once shows up as id, id(2), id(3); one sanction hits every login."""
    return re.sub(r"\(\d+\)$", "", uid)


def merge_sessions(kicks: list[dict], window: float = 10.0) -> list[dict]:
    """One record per person and sanction: same base id and action within `window` s, keeping the record that has
    the person's chat."""
    out: list[dict] = []
    for k in kicks:
        prev = next((p for p in reversed(out) if base_id(p["user"]) == base_id(k["user"])
                     and p["action"] == k["action"] and k["t"] - p["t"] <= window), None)
        if prev is None:
            out.append(k)
            continue
        ids = prev.setdefault("logins", [prev["user"]])
        ids.append(k["user"])
        if not prev.get("last_meaningful") and k.get("last_meaningful"):
            keep = dict(k, logins=ids)
            out[out.index(prev)] = keep
    return out


def main(bj: str, bno: str | None, context_sec: float) -> Path:
    base = ROOT / "data" / "live" / bj
    d = base / bno if bno else max((p for p in base.iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime)
    kicks = merge_sessions([json.loads(l) for l in (d / "kicks.jsonl").read_text(encoding="utf-8").splitlines()
                            if l.strip()])
    meta = (d / "meta.json").read_text(encoding="utf-8").splitlines()
    title = json.loads(meta[-1]).get("TITLE", "") if meta else ""
    n_kick = sum(k["action"] == "kick" for k in kicks)
    md = [f"# {bj} 제재 기록 — {title}", "",
          f"방송 {d.name} · 강퇴 {n_kick}건 · 채금 {len(kicks) - n_kick}건 · 갱신 {time.strftime('%Y-%m-%d %H:%M')}", "",
          "`>>` 표시는 제재된 사람의 채팅. 사유를 알려주면 채널 정책에 기록한다.", ""]
    for i, k in enumerate(kicks, 1):
        act = "강퇴" if k["action"] == "kick" else f"채금 {k.get('dur') or ''}초".strip()
        last = k["last_meaningful"]["m"] if k.get("last_meaningful") else "(직전 의미 있는 채팅 없음)"
        who = ", ".join(k.get("logins", [k["user"]]))
        md += [f"## {i}. {hms(k['t'])} {act} — {k['nick'] or ''} ({who})", "",
               f"**직전 채팅:** {last}", ""]
        mine = [x["m"] for x in k["user_recent"]]
        if len(mine) > 1:
            md += ["본인 최근 채팅: " + " / ".join(m[:40] for m in mine[-8:]), ""]
        md.append("```")
        for r in k["room_before"]:
            if r["t"] >= k["t"] - context_sec:
                mark = ">>" if base_id(r["u"]) == base_id(k["user"]) else "  "
                msg = " ".join(r["m"].split())[:70]
                md.append(f"{mark} {r['t'] - k['t']:6.1f}s  {r['u'][:16]:16} {msg}")
        md += ["```", ""]
    out = d / "kicks_review.md"
    out.write_text("\n".join(md), encoding="utf-8")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("bj_id")
    ap.add_argument("broad_no", nargs="?")
    ap.add_argument("--context-sec", type=float, default=20)
    a = ap.parse_args()
    print(main(a.bj_id, a.broad_no, a.context_sec))
