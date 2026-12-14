"""Collect one streamer's live SOOP chat with the operators' kicks and mutes (ground truth for per-streamer moderation).

VOD chat replays have no kick/mute events, so sanctions can only be captured live. For each kick/mute this writes the
target's recent chats (last meaningful one marked) and the room's chat right before it, so a model can later learn
from the context the operator saw. Ordinary chat is only held in memory for that context (the VOD replay has it);
--save-all-chat also writes every chat and frame to events.jsonl.

usage: python scripts/moderation/live_collect.py BJ_ID [--wait-hours 20] [--stop-after-offline-min 15] [--save-all-chat]
  Waits until BJ_ID is live, collects until the broadcast has been off for --stop-after-offline-min minutes.
  -> data/live/BJ_ID/<broad_no>/ kicks.jsonl, meta.json, collect.log (+ events.jsonl with --save-all-chat)
Read-only: joins the chat room and never sends a chat.
"""
import argparse
import asyncio
import json
import sys
import time
from collections import Counter, defaultdict, deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from chat_cut.chat_filter import should_skip  # noqa: E402
from chat_cut.chat_ingest import (  # noqa: E402
    SOOP_FIELD_SEPARATOR, SOOP_PREFIX, _send_soop_ping, build_soop_connect_packet, build_soop_join_packet,
    parse_soop_moderation_frame)
from chat_cut.soop import _extract_broad_no, _fetch_live_channel, build_soop_ws_url  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import review_kicks  # noqa: E402

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/144.0.0.0 Safari/537.36")
USER_CHATS = 30      # recent chats kept per user
ROOM_CHATS = 300     # recent chats kept for the whole room
CONTEXT_SEC = 60     # room chat saved with each sanction
OTHER_PER_CODE = 300  # raw samples kept per unknown service code
SILENT_RECONNECT = 120


def now() -> float:
    return time.time()


def stamp(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


def live_info(bj: str):
    """(broad_no, channel dict) when live, else None."""
    try:
        bno = _extract_broad_no(f"https://play.sooplive.co.kr/{bj}", bj)
        ch = _fetch_live_channel(bj, bno)
        return bno, ch
    except Exception:
        return None


class Session:
    def __init__(self, bj: str, bno: int, ch: dict, save_all: bool):
        self.dir = ROOT / "data" / "live" / bj / str(bno)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.save_all = save_all
        self.bj, self.bno = bj, str(bno)
        self.events = open(self.dir / "events.jsonl", "a", encoding="utf-8") if save_all else None
        self.kicks = open(self.dir / "kicks.jsonl", "a", encoding="utf-8")
        self.logf = open(self.dir / "collect.log", "a", encoding="utf-8")
        meta = {k: ch.get(k) for k in ("BJID", "BJNICK", "TITLE", "CATE", "CATEGORY_TAGS", "CHATNO", "BNO")
                if k in ch}
        meta["started_collecting"] = stamp(now())
        with open(self.dir / "meta.json", "a", encoding="utf-8") as f:
            f.write(json.dumps(meta, ensure_ascii=False) + "\n")
        self.user = defaultdict(lambda: deque(maxlen=USER_CHATS))
        self.room = deque(maxlen=ROOM_CHATS)
        self.counts = Counter()
        self.other = Counter()

    def log(self, msg: str) -> None:
        line = f"[{stamp(now())}] {msg}"
        print(line, flush=True)
        self.logf.write(line + "\n")
        self.logf.flush()

    def write(self, rec: dict) -> None:
        if self.events:
            self.events.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def flush(self) -> None:
        if self.events:
            self.events.flush()
        self.kicks.flush()

    def handle(self, payload) -> None:
        if isinstance(payload, str):
            payload = payload.encode("utf-8", errors="ignore")
        if not payload.startswith(SOOP_PREFIX) or len(payload) < 6:
            return
        t = round(now(), 3)
        code = payload[2:6].decode("ascii", errors="ignore")
        parts = [p.decode("utf-8", errors="ignore") for p in payload.split(SOOP_FIELD_SEPARATOR)[1:]]

        if code == "0005":  # chat
            if len(parts) < 2 or not parts[0].strip():
                return
            msg, uid = parts[0].strip(), parts[1].strip()
            self.write({"t": t, "k": "chat", "u": uid, "m": msg, "f": parts[2:]})
            self.user[uid].append((t, msg))
            self.room.append((t, uid, msg))
            self.counts["chat"] += 1
            return

        ev = parse_soop_moderation_frame(payload, timestamp=t)
        if ev is not None:
            self.counts[ev.action] += 1
            self.write({"t": t, "k": ev.action, "u": ev.target_user_id, "nick": ev.target_nickname,
                        "dur": ev.duration_sec, "code": code, "f": parts})
            recent = list(self.user.get(ev.target_user_id, []))
            last = next(((ts, m) for ts, m in reversed(recent) if not should_skip(m)), None)
            rec = {"t": t, "time": stamp(t), "action": ev.action, "code": code, "user": ev.target_user_id,
                   "nick": ev.target_nickname, "dur": ev.duration_sec,
                   "last_meaningful": {"t": last[0], "m": last[1]} if last else None,
                   "user_recent": [{"t": ts, "m": m} for ts, m in recent],
                   "room_before": [{"t": ts, "u": u, "m": m} for ts, u, m in self.room if ts >= t - CONTEXT_SEC],
                   "raw": parts}
            self.kicks.write(json.dumps(rec, ensure_ascii=False) + "\n")
            self.kicks.flush()
            self.review()
            said = last[1][:50] if last else "(직전 의미 있는 채팅 없음)"
            self.log(f"{ev.action.upper()} {ev.target_user_id} ({ev.target_nickname}) <- {said}")
            return

        if code in ("0076", "0008"):  # unkick / unmute etc.: keep raw
            self.write({"t": t, "k": f"raw{code}", "f": parts})
            return
        if code != "0004":  # join/leave is huge and not needed
            self.other[code] += 1
            if self.other[code] <= OTHER_PER_CODE:
                self.write({"t": t, "k": f"code{code}", "f": [p[:300] for p in parts]})

    def review(self) -> None:
        try:
            review_kicks.main(self.bj, self.bno, 20)  # readable kicks_review.md, refreshed on every sanction
        except Exception as exc:
            self.log(f"review page failed: {exc}")

    def summary(self) -> str:
        top = ", ".join(f"{c}×{n}" for c, n in self.other.most_common(6))
        return f"chat {self.counts['chat']}  kick {self.counts['kick']}  mute {self.counts['mute']}  | other {top}"


async def collect(sess: Session, bj: str, ch: dict) -> None:
    import websockets

    ws_url = build_soop_ws_url(str(ch.get("CHDOMAIN") or ch.get("CTIP") or ""), bj, int(ch.get("CHPT") or 8000) + 1)
    kw = {"subprotocols": ["chat"], "max_size": None, "ping_interval": None, "ping_timeout": None,
          "additional_headers": {"User-Agent": UA, "Origin": "https://play.sooplive.co.kr",
                                 "Referer": "https://play.sooplive.co.kr/"}}
    async with websockets.connect(ws_url, **kw) as ws:
        await ws.send(build_soop_connect_packet())
        await ws.recv()
        await asyncio.sleep(0.2)
        await ws.send(build_soop_join_packet(str(ch.get("CHATNO") or "")))
        ping = asyncio.create_task(_send_soop_ping(ws))
        sess.log(f"connected {ws_url} chat_no={ch.get('CHATNO')}")
        last_frame, last_report = now(), now()
        try:
            while True:
                try:
                    payload = await asyncio.wait_for(ws.recv(), timeout=5)
                    last_frame = now()
                    sess.handle(payload)
                except asyncio.TimeoutError:
                    if now() - last_frame > SILENT_RECONNECT:
                        sess.log("no frames for 2 min, reconnecting")
                        return
                if now() - last_report > 300:
                    sess.flush()
                    sess.log(sess.summary())
                    last_report = now()
        finally:
            ping.cancel()
            sess.flush()


async def main(bj: str, wait_hours: float, stop_after_offline_min: float, save_all: bool) -> None:
    deadline = now() + wait_hours * 3600
    sessions: dict[int, Session] = {}
    offline_since = None
    while True:
        info = live_info(bj)
        if info is None:
            if sessions:
                offline_since = offline_since or now()
                if now() - offline_since > stop_after_offline_min * 60:
                    for s in sessions.values():
                        s.log("broadcast ended -> " + s.summary())
                    return
            elif now() > deadline:
                print(f"{bj} did not go live within {wait_hours} h")
                return
            await asyncio.sleep(60)
            continue
        offline_since = None
        bno, ch = info
        if bno not in sessions:
            sessions[bno] = Session(bj, bno, ch, save_all)
            sessions[bno].log(f"live: {ch.get('BJNICK')} / {ch.get('TITLE')} (broad_no {bno})")
        try:
            await collect(sessions[bno], bj, ch)
        except Exception as exc:  # network drops: retry
            sessions[bno].log(f"disconnected: {type(exc).__name__}: {exc}")
        await asyncio.sleep(5)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("bj_id")
    ap.add_argument("--wait-hours", type=float, default=20)
    ap.add_argument("--stop-after-offline-min", type=float, default=15)
    ap.add_argument("--save-all-chat", action="store_true", help="also write every chat to events.jsonl")
    a = ap.parse_args()
    asyncio.run(main(a.bj_id, a.wait_hours, a.stop_after_offline_min, a.save_all_chat))
