"""스트리머별 쇼츠 스튜디오: a local web UI over short_pipeline.py (peaks -> draft -> proofread -> build).

  .venv-qwen\\Scripts\\python.exe scripts/highlights/shorts_web.py [--port 8800]
  -> http://127.0.0.1:8800

Streamers are listed in data/streamers.json. Every pipeline step runs short_pipeline.py in a subprocess with the
.venv-qwen Python; the GPU steps (draft, build) run one at a time, logs go to outputs/work/_jobs/.
Viewers see each streamer's latest highlights first, then one card per broadcast day. Nothing is analysed on its
own: a day is analysed (peaks + one frame per highlight) when someone opens it. The background scanner only refreshes
the SOOP replay lists and fills in missing frames.
The 관리 모드 cookie shows the operator tools (draft, proofread, build, job logs).
Binds to 127.0.0.1 only: the pipeline writes files and downloads from SOOP, so it is not meant to be exposed.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
WORK = ROOT / "outputs" / "work"
SHORTS = ROOT / "outputs" / "shorts"
JOBS_DIR = WORK / "_jobs"
STREAMERS = ROOT / "data" / "streamers.json"
SHORT_TITLES = ROOT / "data" / "short_titles.json"   # titles of shorts built before short.json; null hides one
POSTERS = SHORTS / "posters"
PIPELINE = HERE / "short_pipeline.py"
UI = HERE / "shorts_web"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/144.0.0.0 Safari/537.36")
BJ_RE = re.compile(r"^[a-z0-9_]{2,30}$")
NAME_RE = re.compile(r"^[\w.-]{1,60}$")
DAY_CUT_H = 6        # a broadcast that runs past midnight belongs to the evening it started
SCAN_EVERY = 15 * 60
WEEK = "월화수목금토일"
sys.path.insert(0, str(HERE))

for p in (WORK, SHORTS, JOBS_DIR):
    p.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="쇼츠 스튜디오")
app.mount("/static", StaticFiles(directory=UI / "static"), name="static")
app.mount("/media/shorts", StaticFiles(directory=SHORTS), name="shorts")
app.mount("/media/work", StaticFiles(directory=WORK), name="work")
templates = Jinja2Templates(directory=UI / "templates")


# ---------------------------------------------------------------- small helpers

def read_json(p: Path, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(p: Path, obj) -> None:
    Path(p).write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def fmt(sec: float) -> str:
    s = int(sec)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def https(url: str) -> str:
    return "https:" + url if url and url.startswith("//") else (url or "")


def check_bj(bj: str) -> str:
    if not BJ_RE.match(bj):
        raise HTTPException(404, "스트리머 아이디 형식이 아닙니다")
    return bj


def check_name(name: str) -> str:
    if not NAME_RE.match(name):
        raise HTTPException(404, "작업 폴더 이름 형식이 아닙니다")
    return name


_cache: dict = {}


def soop_get(url: str, ttl: float = 120):
    hit = _cache.get(url)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://www.sooplive.co.kr/"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read().decode("utf-8"))
    _cache[url] = (time.time(), data)
    return data


# ---------------------------------------------------------------- streamers and local state

def load_streamers() -> list[dict]:
    data = read_json(STREAMERS)
    if data is None:
        data = [{"id": "phonics1", "name": "김민교", "profile": "https://profile.img.sooplive.co.kr/LOGO/ph/phonics1/phonics1.jpg"}]
        STREAMERS.parent.mkdir(parents=True, exist_ok=True)
        write_json(STREAMERS, data)
    return data


def streamer(bj: str) -> dict:
    for s in load_streamers():
        if s["id"] == bj:
            return s
    raise HTTPException(404, "등록되지 않은 스트리머입니다")


def local_vods() -> dict[int, dict]:
    """title_no -> cached view.json data, for every VOD the pipeline has touched."""
    out = {}
    for d in WORK.iterdir():
        if d.is_dir() and d.name.isdigit():
            v = read_json(d / "view.json")
            if v and "data" in v:
                out[int(d.name)] = v["data"]
    return out


def peaks_of(title_no: int):
    return read_json(WORK / str(title_no) / "peaks.json")


def drafts_of(title_no: int) -> list[dict]:
    """Work folders under outputs/work/TITLE_NO with a short.json, newest first."""
    base = WORK / str(title_no)
    out = []
    if not base.is_dir():
        return out
    for d in base.iterdir():
        sj = d / "short.json"
        if d.is_dir() and sj.exists():
            s = read_json(sj, {})
            video = short_file(title_no, s)
            out.append({"name": d.name, "title": s.get("title", ""), "start": s.get("start"), "end": s.get("end"),
                        "cues": len(s.get("cues", [])), "video": video, "mtime": sj.stat().st_mtime})
    return sorted(out, key=lambda x: -x["mtime"])


def short_file(title_no: int, s: dict) -> str | None:
    if s.get("start") is None or s.get("end") is None:
        return None
    f = SHORTS / f"short_{title_no}_{int(float(s['start']))}-{int(float(s['end']))}.mp4"
    return f.name if f.exists() else None


def shorts_of(title_nos) -> list[dict]:
    """Finished shorts for these VODs, with the title from the matching short.json when there is one."""
    items = []
    for t in title_nos:
        titled = {}
        for d in drafts_of(t):
            if d["video"]:
                titled[d["video"]] = d
        for f in sorted(SHORTS.glob(f"short_{t}_*.mp4"), key=lambda p: -p.stat().st_mtime):
            d = titled.get(f.name)
            m = re.match(rf"short_{t}_(\d+)-(\d+)", f.name)
            rng = f"{fmt(int(m[1]))}–{fmt(int(m[2]))}" if m else f.stem
            items.append({"file": f.name, "title_no": t, "title": d["title"] if d else "", "range": rng,
                          "draft": d["name"] if d else None, "mtime": f.stat().st_mtime,
                          "size_mb": round(f.stat().st_size / 1e6, 1)})
    return sorted(items, key=lambda x: -x["mtime"])


def streamer_stats(bj: str) -> dict:
    vods = [t for t, v in local_vods().items() if v.get("bj_id") == bj]
    strong = sum(sum(1 for c in (peaks_of(t) or []) if c.get("strong")) for t in vods)
    return {"vods": len([t for t in vods if peaks_of(t) is not None]), "strong": strong,
            "shorts": len(shorts_of(vods))}


# ---------------------------------------------------------------- days and viewer highlights

def bday(stamp: str) -> date:
    return (datetime.strptime(stamp[:19], "%Y-%m-%d %H:%M:%S") - timedelta(hours=DAY_CUT_H)).date()


def today() -> date:
    return (datetime.now() - timedelta(hours=DAY_CUT_H)).date()


def rel_day(d: date) -> str:
    n = (today() - d).days
    return "오늘" if n <= 0 else "어제" if n == 1 else f"{n}일 전" if n < 7 else f"{d.month}월 {d.day}일"


def day_label(d: date) -> str:
    return f"{d.month}월 {d.day}일 ({WEEK[d.weekday()]})"


def vod_list(bj: str, pages: int = 2, cached_only: bool = False) -> list[dict]:
    """The streamer's recent replays from SOOP, newest first, each with its broadcast day."""
    out = []
    for p in range(1, pages + 1):
        url = f"https://chapi.sooplive.co.kr/api/{bj}/vods/review?orderby=reg_date&perPage=20&page={p}"
        hit = _cache.get(url)
        if cached_only and hit:          # any age: the scanner refreshes it every SCAN_EVERY
            data = hit[1]
        elif cached_only and p > 1:
            break
        else:
            data = soop_get(url, ttl=300)  # first page view after a restart, before the scanner got here
        for v in data.get("data", []):
            ucc = v.get("ucc") or {}
            out.append({"title_no": v["title_no"], "title": v.get("title_name", ""), "reg": v.get("reg_date", ""),
                        "day": bday(v["reg_date"]), "thumb": https(ucc.get("thumb", "")),
                        "duration": fmt(ucc.get("total_file_duration", 0) / 1000)})
    return out


def peaks_state(t: int) -> str:
    active = any(j["title_no"] == t and j["kind"] == "peaks" and j["status"] in ("queued", "running")
                 for j in JOBS.values())
    pk = peaks_of(t)
    if pk is not None:
        return "stale" if pk and "talk" not in pk[0] and not active else "done"
    if any(j["title_no"] == t and j["kind"] == "peaks" and j["status"] in ("queued", "running") for j in JOBS.values()):
        return "running"
    if (WORK / str(t) / "peaks_failed").exists():
        return "failed"
    return "todo"


ROUGH = {"시발": "ㅅㅂ", "씨발": "ㅅㅂ", "존나": "ㅈㄴ", "병신": "ㅂㅅ"}
ROUGH_RE = re.compile("|".join(ROUGH))
# what is left after this must be real syllables: lone jamo (ㅋㅋ, ㅔㅔㅔ, ㄹㅈㄷ) and stock 웃기네 phrases do not count
FILLER_RE = re.compile(r"[ㄱ-ㅣ\s!?.~^]+|개?웃기네|웃겨|웃김|레전드|존나|시발|씨발")


def quote_of(funny: list[str], talk: list[str] | None = None) -> str:
    """A caption from the viewers: a 웃기네 line that names the scene, else the most repeated thing said."""
    named = [l for l in funny if len(FILLER_RE.sub("", l)) >= 2]
    said = [l for l in (talk or []) if len(FILLER_RE.sub("", l)) >= 4]   # skip 'ㄱㄷㄴ'-style one-word reactions
    pool = named or said or funny or (talk or [])
    if not pool:
        return ""
    best = max(pool, key=lambda l: (not ROUGH_RE.search(l), len(FILLER_RE.sub("", l)) >= 2, -pool.index(l)))
    best = re.sub(r"([ㅋㅎㅠㅜ])\1{3,}", r"\1\1\1", " ".join(best.split()))   # ㅋㅋㅋㅋㅋㅋㅋㅋ -> ㅋㅋㅋ
    return ROUGH_RE.sub(lambda m: ROUGH[m[0]], best)[:42]


def highlights_of(t: int, meta: dict, s: dict | None = None) -> list[dict]:
    """Viewer cards for one replay: STRONG moments, plus clear spikes (3x the usual laughter, 25+ messages)."""
    drafts = drafts_of(t)
    out = []
    for c in peaks_of(t) or []:
        ratio = c["laugh"] / max(c["base"], 1)
        if not (c["strong"] or (ratio >= 3 and c["laugh"] >= 25)):
            continue
        short = next((d for d in drafts if d["video"] and float(d["start"]) < c["end"]
                      and float(d["end"]) > c["start"] - 45), None)
        thumb = WORK / str(t) / "thumbs" / f"{c['start']}.jpg"
        out.append({
            "title_no": t, "start": c["start"], "burst": c["burst"], "strong": c["strong"], "score": c["score"],
            "ratio": round(ratio, 1), "laugh": c["laugh"], "users": c.get("funny_users", 0),
            "quote": (short["title"].replace("|", " ") if short and short["title"] else quote_of(c.get("funny_lines", []), c.get("talk"))),
            "vod_title": meta.get("title", ""), "day": meta.get("day"),
            "thumb": f"/media/work/{t}/thumbs/{thumb.name}" if thumb.exists() else meta.get("thumb", ""),
            "short": short["video"] if short else None, "draft": short["name"] if short else None,
            "streamer": s})
    return out


def rank(items: list[dict]) -> list[dict]:
    return sorted(items, key=lambda h: (bool(h["short"]), h["strong"], h["ratio"]), reverse=True)


def day_groups(bj: str) -> list[dict]:
    """Broadcast days with their replays, newest first."""
    days: dict[date, list] = {}
    for v in vod_list(bj):
        days.setdefault(v["day"], []).append(v)
    out = []
    for d, vods in days.items():
        states = [peaks_state(v["title_no"]) for v in vods]
        hls = rank([h for v in vods for h in highlights_of(v["title_no"], v)])
        out.append({"day": d, "iso": d.isoformat(), "rel": rel_day(d), "label": day_label(d), "vods": vods,
                    "highlights": hls, "pending": sum(st in ("todo", "running") for st in states),
                    "running": "running" in states})
    return out


# ---------------------------------------------------------------- viewer: finished shorts only

def poster_of(f: Path) -> str:
    """A still of the short (title included), made once with ffmpeg and cached next to the shorts."""
    POSTERS.mkdir(exist_ok=True)
    jpg = POSTERS / f"{f.stem}.jpg"
    if not jpg.exists() or jpg.stat().st_mtime < f.stat().st_mtime:
        import eval_clips as ec
        subprocess.run([ec.ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-ss", "1.5", "-i", str(f),
                        "-frames:v", "1", "-vf", "scale=360:-2", "-q:v", "4", str(jpg)], timeout=60)
    return f"/media/shorts/posters/{jpg.name}?v={int(f.stat().st_mtime)}"


def viewer_shorts(bj: str | None = None) -> list[dict]:
    """Every finished short of a registered streamer, newest broadcast day first, strongest laughter first."""
    legacy = read_json(SHORT_TITLES, {}) or {}
    streamers = {st["id"]: st for st in load_streamers()}
    views = local_vods()
    out = []
    for f in SHORTS.glob("short_*.mp4"):
        m = re.match(r"short_(\d+)_(\d+)-(\d+)", f.name)
        if not m or (f.name in legacy and legacy[f.name] is None):
            continue
        t, start, end = int(m[1]), int(m[2]), int(m[3])
        view = views.get(t)
        who = (view or {}).get("bj_id")
        if who not in streamers or (bj and who != bj):
            continue
        draft = next((d for d in drafts_of(t) if d["video"] == f.name), None)
        title = ((draft or {}).get("title") or legacy.get(f.name) or "").replace("|", " ")
        c = next((c for c in peaks_of(t) or [] if c["start"] - 60 <= start <= c["end"]), None)
        day = bday(view.get("broad_start") or view.get("write_tm", ""))
        out.append({"file": f.name, "title": " ".join(title.split()) or "하이라이트", "title_no": t,
                    "start": start, "end": end, "streamer": streamers[who], "day": day, "rel": rel_day(day),
                    "label": day_label(day), "vod_title": view.get("full_title", ""), "poster": poster_of(f),
                    "ratio": round(c["laugh"] / max(c["base"], 1), 1) if c else None,
                    "draft": draft["name"] if draft else None})
    return sorted(out, key=lambda x: (x["day"], x["ratio"] or 0), reverse=True)


def by_day(items: list[dict]) -> list[dict]:
    days: dict[date, list] = {}
    for it in items:
        days.setdefault(it["day"], []).append(it)
    return [{"day": d, "iso": d.isoformat(), "rel": rel_day(d), "label": day_label(d), "shorts": its}
            for d, its in sorted(days.items(), reverse=True)]


# ---------------------------------------------------------------- jobs

JOBS: dict[str, dict] = {}
_lock = threading.Lock()
_gpu = threading.Semaphore(1)   # draft / build use the GPU: one at a time
_net = threading.Semaphore(2)   # peaks only downloads chat


def start_job(kind: str, title_no: int, args: list, label: str, bj: str, link: str) -> dict:
    with _lock:
        for j in JOBS.values():
            if j["args"] == args and j["status"] in ("queued", "running"):
                return j
        jid = time.strftime("%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        job = {"id": jid, "kind": kind, "title_no": title_no, "args": args, "label": label, "bj": bj, "link": link,
               "status": "queued", "created": time.time(), "started": None, "ended": None, "code": None,
               "log": str(JOBS_DIR / f"{jid}.log")}
        JOBS[jid] = job
    threading.Thread(target=_run_job, args=(job,), daemon=True).start()
    return job


def _run_job(job: dict) -> None:
    gate = _net if job["kind"] == "peaks" else _gpu
    with gate:
        job["status"], job["started"] = "running", time.time()
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", PYTHONUNBUFFERED="1")
        with open(job["log"], "w", encoding="utf-8") as log:
            try:
                p = subprocess.run([sys.executable, str(PIPELINE), *job["args"]], cwd=ROOT, env=env,
                                   stdout=log, stderr=subprocess.STDOUT)
                job["code"] = p.returncode
            except Exception as exc:  # noqa: BLE001 - shown to the user in the log
                log.write(f"\n실행 실패: {exc}\n")
                job["code"] = -1
        if job["kind"] == "peaks":
            marker = WORK / str(job["title_no"]) / "peaks_failed"
            if job["code"] == 0:
                marker.unlink(missing_ok=True)
                try:
                    grab_thumbs(job["title_no"])
                except Exception as exc:  # noqa: BLE001 - frames are optional
                    with open(job["log"], "a", encoding="utf-8") as log:
                        log.write(f"\n화면 캡처 실패 (하이라이트는 정상): {exc}\n")
            else:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text(time.strftime("%Y-%m-%d %H:%M"), encoding="utf-8")
        job["status"] = "done" if job["code"] == 0 else "failed"
        job["ended"] = time.time()


def grab_thumbs(t: int, top: int = 10) -> None:
    """One frame per highlight, a few seconds before the chat burst (chat lags the scene)."""
    import eval_clips as ec   # pipeline helpers, loaded on first use
    import make_shorts as ms
    view = (read_json(WORK / str(t) / "view.json") or {}).get("data")
    if not view:
        return
    out = WORK / str(t) / "thumbs"
    out.mkdir(exist_ok=True)
    for c in (peaks_of(t) or [])[:top]:
        f = out / f"{c['start']}.jpg"
        if f.exists():
            continue
        url, local = ec.locate(view["files"], max(c["burst"] - 8, 0))
        subprocess.run([ec.ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-user_agent", ms.UA,
                        "-headers", f"Referer: {ms.REF}\r\n", "-ss", f"{local:.2f}", "-i", ms.best_variant(url),
                        "-frames:v", "1", "-vf", "scale=640:-2", "-q:v", "4", str(f)], check=True, timeout=90)


def analyse(t: int, bj: str) -> None:
    if peaks_state(t) in ("todo", "stale"):
        start_job("peaks", t, ["peaks", str(t)], f"하이라이트 찾기 · {t}", bj, f"/v/{t}?bj={bj}")


def scanner() -> None:
    """Every SCAN_EVERY: refresh the replay lists (no analysis) and fill in missing frames of analysed replays."""
    time.sleep(3)
    while True:
        for s in load_streamers():
            try:
                vod_list(s["id"], pages=1)
            except Exception as exc:  # noqa: BLE001
                print(f"[scan] {s['id']}: {exc}")
        for t in local_vods():   # frames for replays analysed before frames existed
            if any(not (WORK / str(t) / "thumbs" / f"{c['start']}.jpg").exists() for c in (peaks_of(t) or [])[:10]):
                try:
                    grab_thumbs(t)
                except Exception as exc:  # noqa: BLE001
                    print(f"[thumbs] {t}: {exc}")
        time.sleep(SCAN_EVERY)


@app.on_event("startup")
def _start_scanner() -> None:
    if os.environ.get("SHORTS_WEB_NO_SCAN") != "1":
        threading.Thread(target=scanner, daemon=True).start()


def job_view(j: dict, tail: int = 0) -> dict:
    out = {k: j[k] for k in ("id", "kind", "title_no", "label", "bj", "link", "status", "code")}
    t0, t1 = j["started"], j["ended"] or time.time()
    out["elapsed"] = int(t1 - t0) if t0 else 0
    if tail:
        try:
            lines = Path(j["log"]).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        out["log"] = "\n".join(lines[-tail:])
    return out


def jobs_for(title_no: int | None = None, bj: str | None = None) -> list[dict]:
    js = sorted(JOBS.values(), key=lambda j: -j["created"])
    if title_no is not None:
        js = [j for j in js if j["title_no"] == title_no]
    if bj is not None:
        js = [j for j in js if j["bj"] == bj]
    return [job_view(j) for j in js]


# ---------------------------------------------------------------- pages

def streamer_cards() -> list[dict]:
    """The collapsible streamer list with each streamer's shorts: today's count, else the total."""
    shorts = viewer_shorts()
    cards = []
    for st in load_streamers():
        mine = [x for x in shorts if x["streamer"]["id"] == st["id"]]
        cards.append({**st, "today": sum(x["day"] == today() for x in mine), "total": len(mine),
                      "last": mine[0]["rel"] if mine else None})
    return sorted(cards, key=lambda c: -c["total"])


def is_studio(request: Request) -> bool:
    return request.cookies.get("studio") == "1"


def page(request: Request, tpl: str, **ctx):
    ctx.setdefault("streamers", load_streamers())
    if tpl in ("home.html", "streamer.html", "day.html"):
        ctx.setdefault("picker", streamer_cards())
    return templates.TemplateResponse(request, tpl, {"fmt": fmt, "studio": is_studio(request), **ctx})


@app.get("/studio/{state}")
def studio_toggle(state: str, back: str = "/"):
    r = RedirectResponse(back if back.startswith("/") and not back.startswith("//") else "/", status_code=303)
    if state == "on":
        r.set_cookie("studio", "1", max_age=30 * 86400, samesite="lax")
    else:
        r.delete_cookie("studio")
    return r


@app.get("/", response_class=HTMLResponse)
def home(request: Request, s: str = ""):
    """The latest day's shorts on top ("오늘의 하이라이트"), earlier days below, with a streamer filter."""
    items = viewer_shorts()
    days = by_day(items)
    per: dict[str, int] = {}
    for it in items:
        per[it["streamer"]["id"]] = per.get(it["streamer"]["id"], 0) + 1
    chips = sorted(({**st, "count": per.get(st["id"], 0)} for st in load_streamers()), key=lambda c: -c["count"])
    sel = s if any(st["id"] == s for st in load_streamers()) else ""
    return page(request, "home.html", top=days[0] if days else None, past=days[1:], chips=chips, sel=sel,
                total=len(items))


@app.post("/streamers")
async def add_streamer(request: Request):
    form = await request.form()
    bj = str(form.get("id", "")).strip().lower()
    if not BJ_RE.match(bj):
        raise HTTPException(400, "SOOP 아이디는 영문 소문자·숫자·_ 2~30자입니다")
    data = load_streamers()
    if not any(s["id"] == bj for s in data):
        try:
            st = soop_get(f"https://chapi.sooplive.co.kr/api/{bj}/station", ttl=3600)
            nick = (st.get("station") or {}).get("user_nick") or st.get("station", {}).get("station_name") or bj
            profile = https(st.get("profile_image", ""))
        except Exception:  # noqa: BLE001
            raise HTTPException(400, f"SOOP에서 {bj} 방송국을 찾지 못했습니다")
        data.append({"id": bj, "name": str(nick).rstrip("."), "profile": profile})
        write_json(STREAMERS, data)
    return RedirectResponse(f"/s/{bj}", status_code=303)


@app.get("/s/{bj}", response_class=HTMLResponse)
def streamer_page(request: Request, bj: str):
    s = streamer(check_bj(bj))
    days = by_day(viewer_shorts(bj))
    replay_days, error = [], None
    if is_studio(request):   # operators also see every broadcast day, to find highlights and make shorts
        try:
            replay_days = day_groups(bj)
        except Exception as exc:  # noqa: BLE001
            error = f"SOOP 다시보기 목록을 불러오지 못했습니다: {exc}"
    return page(request, "streamer.html", s=s, top=days[0] if days else None, days=days, replay_days=replay_days,
                error=error)


@app.get("/s/{bj}/d/{iso}", response_class=HTMLResponse)
def day_page(request: Request, bj: str, iso: str):
    s = streamer(check_bj(bj))
    try:
        want = date.fromisoformat(iso)
    except ValueError:
        raise HTTPException(404, "날짜 형식이 아닙니다")
    shorts = [x for x in viewer_shorts(bj) if x["day"] == want]
    d = None
    if is_studio(request):
        d = next((x for x in day_groups(bj) if x["day"] == want), None)
        for h in (d or {}).get("highlights", []):
            h["streamer"] = s
    if not shorts and d is None:
        raise HTTPException(404, "이 날은 아직 쇼츠가 없어요")
    return page(request, "day.html", s=s, d=d, shorts=shorts, iso=iso, rel=rel_day(want), label=day_label(want))


@app.get("/v/{title_no}", response_class=HTMLResponse)
def vod_page(request: Request, title_no: int):
    view = (read_json(WORK / str(title_no) / "view.json") or {}).get("data")
    bj = view.get("bj_id") if view else request.query_params.get("bj", "")
    s = streamer(check_bj(bj)) if bj else None
    pk = peaks_of(title_no)
    drafts = drafts_of(title_no)
    cands, used = [], set()
    for i, c in enumerate(pk or [], 1):
        # a draft belongs to the candidate whose window it overlaps most (drafts may move the start by ~30 s)
        near = [d for d in drafts if d["start"] is not None and d["name"] not in used
                and float(d["start"]) < c["end"] and float(d["end"]) > c["start"] - 45]
        used.update(d["name"] for d in near)
        cands.append({**c, "rank": i, "ratio": round(c["laugh"] / max(c["base"], 1), 1), "drafts": near})
    loose = [d for d in drafts if d["name"] not in used]
    return page(request, "vod.html", s=s, bj=bj, view=view, title_no=title_no, cands=cands, analyzed=pk is not None,
                loose=loose, shorts=shorts_of([title_no]), jobs=jobs_for(title_no=title_no)[:6])


@app.get("/edit/{title_no}/{name}", response_class=HTMLResponse)
def edit_page(request: Request, title_no: int, name: str):
    d = WORK / str(title_no) / check_name(name)
    short = read_json(d / "short.json")
    if short is None:
        raise HTTPException(404, "short.json이 없습니다")
    view = (read_json(WORK / str(title_no) / "view.json") or {}).get("data") or {}
    s = streamer(view["bj_id"]) if view.get("bj_id") and any(x["id"] == view["bj_id"] for x in load_streamers()) else None
    draft = (d / "draft.md").read_text(encoding="utf-8") if (d / "draft.md").exists() else ""
    sections, cur = {}, None
    for line in draft.splitlines():
        if line.startswith("## "):
            cur = line[3:].strip()
            sections[cur] = []
        elif cur:
            sections[cur].append(line)
    asr, chat = [], []
    for line in next((v for k, v in sections.items() if k.startswith("Cohere")), []):
        m = re.match(r"-\s*\[\s*([\d.]+)\s*-\s*([\d.]+)\]\s*(.*)", line)
        if m:
            asr.append({"s": float(m[1]), "e": float(m[2]), "text": m[3]})
    for line in next((v for k, v in sections.items() if k.startswith("채팅")), []):
        m = re.match(r"-\s*(-?\d+)s\s+ㅋ/\?\? ×(\d+)\s*(.*)", line)
        if m:
            chat.append({"t": int(m[1]), "n": int(m[2]), "text": m[3].replace(" / ", " · ")})
    frames = sorted((d / "frames").glob("*.jpg")) if (d / "frames").is_dir() else []
    return page(request, "edit.html", s=s, view=view, title_no=title_no, name=name, short=short,
                asr=asr, chat=chat, chat_max=max([c["n"] for c in chat] + [1]),
                frames=[f"/media/work/{title_no}/{name}/frames/{f.name}" for f in frames],
                video=short_file(title_no, short), jobs=jobs_for(title_no=title_no)[:4])


# ---------------------------------------------------------------- actions (JSON)

@app.post("/api/day/{bj}/{iso}")
def api_analyse_day(bj: str, iso: str):
    """The 하이라이트 찾기 button: analyse that day's replays. Only an explicit click starts analysis."""
    check_bj(bj)
    try:
        want = date.fromisoformat(iso)
    except ValueError:
        raise HTTPException(400, "날짜 형식이 아닙니다")
    vods = [v for v in vod_list(bj) if v["day"] == want]
    for v in vods:
        if peaks_state(v["title_no"]) == "failed":
            (WORK / str(v["title_no"]) / "peaks_failed").unlink(missing_ok=True)   # a click retries
        analyse(v["title_no"], bj)
    return {"started": len(vods)}


@app.post("/api/peaks/{title_no}")
def api_peaks(title_no: int, bj: str = ""):
    j = start_job("peaks", title_no, ["peaks", str(title_no)], f"하이라이트 찾기 · {title_no}", bj,
                  f"/v/{title_no}?bj={bj}")
    return job_view(j)


@app.post("/api/draft/{title_no}")
async def api_draft(title_no: int, request: Request):
    body = await request.json()
    start, end = float(body["start"]), float(body["end"])
    if not 0 <= start < end or end - start > 180:
        raise HTTPException(400, "구간은 0초 이상, 3분 이하여야 합니다")
    name = f"{int(start)}-{int(end)}"
    view = (read_json(WORK / str(title_no) / "view.json") or {}).get("data") or {}
    j = start_job("draft", title_no, ["draft", str(title_no), str(start), str(end), "--name", name],
                  f"초안 만들기 · {fmt(start)}", view.get("bj_id", ""), f"/edit/{title_no}/{name}")
    return job_view(j)


@app.post("/api/save/{title_no}/{name}")
async def api_save(title_no: int, name: str, request: Request):
    d = WORK / str(title_no) / check_name(name)
    short = read_json(d / "short.json")
    if short is None:
        raise HTTPException(404, "short.json이 없습니다")
    body = await request.json()
    cues = [{"display": str(c.get("display", "")).strip(), "spoken": str(c.get("spoken", "")).strip()}
            for c in body.get("cues", []) if str(c.get("display", "")).strip() or str(c.get("spoken", "")).strip()]
    short.update({"title": str(body.get("title", "")).strip(), "start": float(body["start"]),
                  "end": float(body["end"]), "credit": str(body.get("credit", short.get("credit", ""))).strip(),
                  "cues": cues})
    if (d / "short.json").exists():
        (d / "short.json.bak").write_text((d / "short.json").read_text(encoding="utf-8"), encoding="utf-8")
    write_json(d / "short.json", short)
    return {"ok": True, "cues": len(cues)}


@app.post("/api/build/{title_no}/{name}")
def api_build(title_no: int, name: str):
    d = WORK / str(title_no) / check_name(name)
    short = read_json(d / "short.json") or {}
    problems = []
    if not short.get("title"):
        problems.append("제목이 비어 있습니다")
    empty = [i + 1 for i, c in enumerate(short.get("cues", [])) if not c.get("spoken", "").strip()]
    if empty:
        problems.append(f"실제 발음(spoken)이 빈 자막: {empty[:8]}번")
    if problems:
        raise HTTPException(400, " · ".join(problems))
    view = (read_json(WORK / str(title_no) / "view.json") or {}).get("data") or {}
    j = start_job("build", title_no, ["build", str(d)], f"쇼츠 만들기 · {short['title'][:20]}", view.get("bj_id", ""),
                  f"/edit/{title_no}/{name}")
    return job_view(j)


@app.get("/api/jobs")
def api_jobs():
    return [job_view(j) for j in sorted(JOBS.values(), key=lambda j: -j["created"])[:20]]


@app.get("/api/jobs/{jid}")
def api_job(jid: str):
    j = JOBS.get(jid)
    if not j:
        raise HTTPException(404, "작업을 찾지 못했습니다")
    return job_view(j, tail=40)


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api/") or request.method == "POST":
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    r = page(request, "error.html", message=exc.detail, code=exc.status_code)
    r.status_code = exc.status_code
    return r


def main() -> None:
    import uvicorn
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8800)
    a = ap.parse_args()
    print(f"쇼츠 스튜디오: http://127.0.0.1:{a.port}")
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
