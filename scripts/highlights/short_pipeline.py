"""SOOP 다시보기 -> vertical short, in three commands with one human (or LLM) proofreading stop in the middle.

  peaks TITLE_NO [--top N]
      Chat-based highlight candidates (ㅋㅋ flood over the local baseline; STRONG = 3+ users saying 웃기네/레전드).
      -> outputs/work/TITLE_NO/peaks.json, printed list with START END for each candidate

  draft TITLE_NO START END [--name NAME] [--asr whisper_large_v3,buzzasr | none]
      Cuts START..END (VOD seconds), transcribes it with Cohere Transcribe 2 (word times) plus Whisper as a second
      opinion, collects the chat and one frame every 5 s, and writes a short.json template to fill in.
      -> outputs/work/TITLE_NO/NAME/  draft.md (read this), short.json (edit this), frames/

  (proofread) edit short.json: trim start/end, write the title ("setup | punch", ㅋ 3-4 times), fix every cue.
      display = subtitle text (ㅈㄴ, T1, 2대2; "" = speech that is not subtitled, e.g. donation TTS)
      spoken  = what was actually said, in Hangul (존나, 티원, 이대이); every word in the cut must be covered,
                in order, because the aligners place exactly these words.

  build WORKDIR [--no-scicom]
      Cohere forced alignment on the whole cut, FuseAlign as a check on <= 29.5 s chunks split between cues, and
      where they disagree by > 0.3 s Scicom as a third vote (a start needs two aligners to agree; see
      cue_timing.py). Cues where no two agree keep Cohere's time and are listed for a listen. Then renders.
      -> outputs/shorts/short_TITLE_NO_START-END.mp4
      Scicom's model is CC BY-NC (non-commercial); --no-scicom leaves disagreements flagged instead.

Run with the .venv-qwen Python; Cohere steps run in .venv-cohere through a subprocess.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import soundfile as sf

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import cue_timing       # noqa: E402
import eval_clips as ec  # noqa: E402
import make_shorts as ms  # noqa: E402
import render_short     # noqa: E402
import vod_laugh_peaks as vp  # noqa: E402

WORK = ROOT / "outputs" / "work"
SHORTS = ROOT / "outputs" / "shorts"
SR = ec.SR
MAX_CHUNK = 29.5
FRAME_EVERY = 5
LINE_GAP, LINE_WORDS = 0.35, 6  # draft cue suggestions: break at a pause or after this many words
CHAT_BIN = 5
REACTION_RE = re.compile(r"[ㅋㅎㄷㅠㅜ?!.~ ]+")  # pure laughter / ?? / ㄷㄷ with nothing else said
VIEW_API = "https://api.m.sooplive.co.kr/station/video/a/view"


# ---------------------------------------------------------------- helpers

def venv_python(name: str) -> str:
    exe = ROOT / name / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not exe.exists():
        raise SystemExit(f"{exe} not found (see scripts/highlights/README.md for the two venvs)")
    return str(exe)


CHILD_ENV = dict(PYTHONIOENCODING="utf-8", PYTHONUTF8="1", PYTHONUNBUFFERED="1",
                 HF_HUB_DISABLE_PROGRESS_BARS="1", TRANSFORMERS_VERBOSITY="error", TQDM_DISABLE="1")
# model_worker.py keeps each environment's models loaded between steps; SHORTS_NO_WORKER=1 turns that off
WORKER_PORTS = {".venv-cohere": 8811, ".venv-qwen": 8812}
WORKER_SCRIPTS = {"cohere_words.py", "align_chunks.py", "asr_chunks.py"}
_worker_locks = {v: threading.Lock() for v in WORKER_PORTS}


def _worker_call(port: int, path: str, obj=None, timeout: float = 2.0):
    if obj is None:
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}")
    else:
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", json.dumps(obj).encode("utf-8"),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def worker(venv: str) -> int | None:
    """Port of venv's model worker, started if it is not running; None if workers are off or it fails to start."""
    port = WORKER_PORTS.get(venv)
    if port is None or os.environ.get("SHORTS_NO_WORKER"):
        return None
    with _worker_locks[venv]:  # warm() and run() may ask at the same moment; start only one
        try:
            _worker_call(port, "/")
            return port
        except OSError:
            return _start_worker(venv, port)


def _start_worker(venv: str, port: int) -> int | None:
    log = WORK / "_jobs" / f"worker_{port}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    flags = (subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW) if os.name == "nt" else 0
    with open(log, "ab") as f:
        subprocess.Popen([venv_python(venv), str(HERE / "model_worker.py"), str(port)], stdout=f,
                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=dict(os.environ, **CHILD_ENV),
                         creationflags=flags, start_new_session=os.name != "nt")
    for _ in range(120):
        time.sleep(0.5)
        try:
            _worker_call(port, "/")
            return port
        except OSError:
            continue
    return None


def warm(venv: str, script: str, backend: str | None = None) -> None:
    """Start venv's worker and load a model in the background, so a later step finds it ready."""
    def go():
        port = worker(venv)
        if port:
            try:
                _worker_call(port, "/warm", {"script": script, "backend": backend})
            except OSError:
                pass
    threading.Thread(target=go, daemon=True).start()


def run(cmd: list) -> None:
    sys.stdout.flush()
    script = Path(str(cmd[1])).name if len(cmd) > 1 else ""
    venv = next((v for v in WORKER_PORTS if v in str(cmd[0])), None)
    port = worker(venv) if venv and script in WORKER_SCRIPTS else None
    if port:
        try:
            res = _worker_call(port, "/run", {"script": script[:-3], "argv": [str(c) for c in cmd[2:]]},
                               timeout=3600)
        except OSError as e:
            print(f"      (모델 서버 연결 실패, 직접 실행: {e})")
        else:
            print(res["out"], end="")
            if not res["ok"]:
                raise SystemExit(f"{script} 실패")
            return
    subprocess.run([str(c) for c in cmd], check=True, env=dict(os.environ, **CHILD_ENV))


def read_json(p: Path):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def write_json(p: Path, obj) -> None:
    Path(p).write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def get_view(title_no: int) -> tuple[Path, dict]:
    """VOD metadata (parts, m3u8 and chat URLs), cached in outputs/work/TITLE_NO/view.json."""
    work = WORK / str(title_no)
    work.mkdir(parents=True, exist_ok=True)
    path = work / "view.json"
    if not path.exists():
        body = urllib.parse.urlencode({"nTitleNo": title_no, "nApiLevel": 10, "nPlaylistIdx": 0}).encode()
        req = urllib.request.Request(VIEW_API, data=body, headers={
            "User-Agent": vp.UA, "Referer": "https://vod.sooplive.co.kr/",
            "Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read().decode("utf-8"))
        if "data" not in data or not data["data"].get("files"):
            raise SystemExit(f"VOD {title_no}: no files in the view API answer ({str(data)[:200]})")
        write_json(path, data)
    return path, read_json(path)["data"]


def credit_of(view: dict) -> str:
    nick = view.get("writer_nick", view.get("bj_id", "")).strip().rstrip(".")
    day = view.get("broad_start", view.get("write_tm", ""))[:10].replace("-", ".")
    return f"SOOP {nick} · {day} 방송"


def chat(title_no: int, view: dict) -> list:
    msgs, _ = vp.load_vod_chat(view, _chat_cache(title_no))
    return msgs


def _chat_cache(title_no: int) -> Path:
    p = WORK / str(title_no) / "chat"
    p.mkdir(parents=True, exist_ok=True)
    return p


def fmt(sec: float) -> str:
    return vp.fmt(sec)


# ---------------------------------------------------------------- peaks

def talk_lines(c: dict, top: int = 12) -> list[str]:
    """What viewers said around the burst (not pure ㅋㅋ, not commands or banners), most repeated first.
    Used as the caption of a highlight on the web page."""
    seen: dict[str, int] = {}
    for t, _, m in c.get("msgs", []):
        if not c["burst"] - 15 <= t < c["burst"] + 10:
            continue
        m = " ".join(m.split())
        if REACTION_RE.fullmatch(m) or m.startswith("!") or "──" in m or len(m) < 3 or len(m) > 40:
            continue
        seen[m] = seen.get(m, 0) + 1
    return [m for m, _ in sorted(seen.items(), key=lambda x: -x[1])[:top]]


def cmd_peaks(a) -> None:
    _, view = get_view(a.title_no)
    msgs, total = vp.load_vod_chat(view, _chat_cache(a.title_no))
    print(f"{view['title_no']}  chat={len(msgs)}  length={fmt(total)}  {view.get('full_title', '')[:50]}")
    picked = vp.rank(vp.candidates(view["title_no"], view.get("full_title", ""), msgs, total), top=a.top)
    vp.report(picked)
    keep = ("start", "end", "burst", "strong", "score", "laugh", "all", "base", "funny_n", "legend_n", "funny_users",
            "funny_lines")
    out = [{**{k: c[k] for k in keep}, "talk": talk_lines(c)} for c in picked]
    write_json(WORK / str(a.title_no) / "peaks.json", out)
    print("\ndraft 명령 예시:")
    for c in out[:6]:
        tag = "STRONG" if c["strong"] else "weak"
        print(f"  python short_pipeline.py draft {a.title_no} {c['start']} {c['end']}   # {tag} {fmt(c['start'])}")


# ---------------------------------------------------------------- draft

def suggest_lines(words: list[dict]) -> list[dict]:
    lines, cur = [], []
    for w in words:
        if cur and (w["s"] - cur[-1]["e"] >= LINE_GAP or len(cur) >= LINE_WORDS):
            lines.append(cur)
            cur = []
        cur.append(w)
    if cur:
        lines.append(cur)
    return [{"s": l[0]["s"], "e": l[-1]["e"], "text": " ".join(w["w"] for w in l)} for l in lines]


def chat_digest(msgs: list) -> list[str]:
    """One line per CHAT_BIN seconds: count of pure ㅋㅋ/?? reactions, then the lines that say something."""
    out = []
    for b0 in range(int(min((t for t, _, _ in msgs), default=0) // CHAT_BIN) * CHAT_BIN,
                    int(max((t for t, _, _ in msgs), default=0)) + 1, CHAT_BIN):
        inbin = [m for t, _, m in msgs if b0 <= t < b0 + CHAT_BIN]
        react = [m for m in inbin if REACTION_RE.fullmatch(m)]
        said = list(dict.fromkeys(" ".join(m.split())[:40] for m in inbin if not REACTION_RE.fullmatch(m)))
        if inbin:
            out.append(f"- {b0:4d}s  ㅋ/?? ×{len(react):<3} " + " / ".join(said[:12]))
    return out


def grab_frames(view: dict, start: float, end: float, out_dir: Path) -> list[tuple[float, str]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    url, local = ec.locate(view["files"], start)
    src = ms.best_variant(url)
    subprocess.run([ec.ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-user_agent", ms.UA,
                    "-headers", f"Referer: {ms.REF}\r\n", "-ss", f"{local:.2f}", "-t", f"{end - start:.2f}",
                    "-i", src, "-vf", f"fps=1/{FRAME_EVERY},scale=480:-2", "-q:v", "4",
                    str(out_dir / "f_%03d.jpg")], check=True)
    return [(k * FRAME_EVERY, p.name) for k, p in enumerate(sorted(out_dir.glob("f_*.jpg")))]


def cmd_draft(a) -> None:
    view_path, view = get_view(a.title_no)
    start, end = float(a.start), float(a.end)
    name = a.name or f"{int(start)}-{int(end)}"
    d = WORK / str(a.title_no) / name
    d.mkdir(parents=True, exist_ok=True)
    url_s, _ = ec.locate(view["files"], start)
    url_e, _ = ec.locate(view["files"], min(end, sum(f["duration"] for f in view["files"]) / 1000 - 0.01))
    if url_s != url_e:
        print("주의: 구간이 VOD 파트 경계를 넘습니다. 앞 파트 끝까지만 잘립니다.")

    warm(".venv-cohere", "cohere_words")
    for b in ([] if a.asr == "none" else [b for b in a.asr.split(",") if b])[:1]:
        warm(".venv-qwen", "asr_chunks", b)
    print("[1/5] 오디오 자르기")
    ec.main(view_path, d, [f"raw={start}-{end}"])
    clips = read_json(d / "clips.json")["raw"]
    chunk_wavs = [d / c[0] for c in clips["chunks"]]

    print("[2/5] Cohere 받아쓰기 (단어 시간 포함)")
    run([venv_python(".venv-cohere"), HERE / "cohere_words.py", "transcribe", d / "raw_full.wav",
         d / "asr_cohere.json"])
    cohere = read_json(d / "asr_cohere.json")

    others = {}
    backends = [] if a.asr == "none" else [b for b in a.asr.split(",") if b]
    for b in backends:
        print(f"[3/5] 참고용 받아쓰기: {b}")
        run([venv_python(".venv-qwen"), HERE / "asr_chunks.py", b, d / f"asr_{b}.json", *chunk_wavs])
        others[b] = read_json(d / f"asr_{b}.json")

    print("[4/5] 채팅")
    msgs = [(t - start, u, m.strip()) for t, u, m in chat(a.title_no, view) if start - 5 <= t < end + 15]
    print("[5/5] 화면 캡처")
    frames = grab_frames(view, start, end, d / "frames")

    lines = suggest_lines(cohere["words"])
    md = [f"# {view.get('full_title', '')}  [{a.title_no}] {fmt(start)} ~ {fmt(end)}",
          f"VOD 링크: https://vod.sooplive.co.kr/player/{a.title_no}?change_second={int(start)}", "",
          "## Cohere 받아쓰기 (주 모델, 구간 시작 기준 초)"]
    md += [f"- [{l['s']:6.2f} - {l['e']:6.2f}] {l['text']}" for l in lines]
    if cohere.get("unaligned"):
        md.append(f"- 시간 못 맞춘 단어: {cohere['unaligned']}")
    for b, hyp in others.items():
        md += ["", f"## {b} (참고: 반복·누락이 잦음, Cohere가 놓친 단어 확인용)"]
        md += [f"- {n} ({c[1]:.1f}-{c[2]:.1f}s): {hyp.get(n, '')}" for n, c in
               ((c[0], c) for c in clips["chunks"])]
    md += ["", f"## 채팅 ({CHAT_BIN}초 묶음, 구간 시작 기준, 채팅은 화면보다 몇 초 늦음)"]
    md += chat_digest(msgs)
    md += ["", f"## 화면 ({FRAME_EVERY}초마다, frames/)"]
    md += [f"- {t:5.1f}s frames/{n}" for t, n in frames]
    md += ["", "## 다음 단계",
           "short.json을 고친 뒤:  python short_pipeline.py build " + str(d)]
    (d / "draft.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    if not (d / "short.json").exists():
        write_json(d / "short.json", {
            "title_no": a.title_no, "start": start, "end": end, "title": "", "credit": credit_of(view),
            # subtitles drop sentence-final periods; ? and ! stay
            "cues": [{"display": l["text"].rstrip(".").rstrip(), "spoken": l["text"]} for l in lines]})
    print(f"\n초안: {d / 'draft.md'}\n교정할 파일: {d / 'short.json'}")


# ---------------------------------------------------------------- build

def cut_audio(d: Path, view_path: Path, view: dict, start: float, end: float) -> Path:
    """16 kHz mono of start..end: sliced from the draft's audio when it covers the span, else downloaded."""
    out = d / "cut.wav"
    clips = d / "clips.json"
    if clips.exists():
        raw = read_json(clips)["raw"]
        if raw["start"] <= start and end <= raw["end"] + 0.01:
            audio, _ = sf.read(d / "raw_full.wav", dtype="float32")
            a0 = int(round((start - raw["start"]) * SR))
            sf.write(out, audio[a0:a0 + int(round((end - start) * SR))], SR)
            return out
    tmp = d / "_cut"
    ec.main(view_path, tmp, [f"cut={start}-{end}"])
    (tmp / "cut_full.wav").replace(out)
    return out


def audio_lag(video: Path, wav: Path, max_lag: float = 4.0) -> float:
    """Seconds by which the video's sound is later (+) or earlier (-) than wav, from 10 ms loudness envelopes."""
    tmp = video.with_suffix(".lag.wav")
    subprocess.run([ec.ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-i", str(video), "-vn", "-ac", "1",
                    "-ar", str(SR), str(tmp)], check=True)
    a, _ = sf.read(tmp, dtype="float32")
    tmp.unlink(missing_ok=True)
    b, _ = sf.read(wav, dtype="float32")
    hop = SR // 100
    n = min(len(a), len(b)) // hop * hop

    def env(x):
        e = np.abs(x[:n]).reshape(-1, hop).mean(1)
        return e - e.mean()
    ea, eb = env(a), env(b)
    m = min(int(max_lag * 100), len(ea) // 2)
    lags = np.arange(-m, m + 1)
    score = [np.dot(ea[max(0, k):len(ea) + min(0, k)], eb[max(0, -k):len(eb) - max(0, k)]) for k in lags]
    return float(lags[int(np.argmax(score))]) / 100


def check_chunks(cues: list[dict], words: list[dict], total: float) -> list[tuple[float, float, list[int]]]:
    """Split the cut into <= MAX_CHUNK s pieces, cutting only between cues and preferring the longest pause."""
    k, spans = 0, []
    for c in cues:
        n = len(c["spoken"].split())
        spans.append((words[k]["s"], words[k + n - 1]["e"]))
        k += n
    chunks, first, t0 = [], 0, 0.0
    while total - t0 > MAX_CHUNK:
        best = None
        for i in range(first, len(cues) - 1):
            cut = (spans[i][1] + spans[i + 1][0]) / 2
            if cut - t0 > MAX_CHUNK:
                break
            gap = spans[i + 1][0] - spans[i][1]
            key = (cut - t0 >= MAX_CHUNK * 0.4, gap)  # a long-enough chunk first, then the longest pause
            if best is None or key > best[0]:
                best = (key, i, cut)
        if best is None:
            raise SystemExit(f"{t0:.1f}s 이후 {MAX_CHUNK}s 안에 자막 사이 끊을 곳이 없습니다. 자막을 더 잘게 나눠주세요.")
        _, i, cut = best
        chunks.append((t0, cut, list(range(first, i + 1))))
        first, t0 = i + 1, cut
    chunks.append((t0, total, list(range(first, len(cues)))))
    return chunks


def cmd_build(a) -> None:
    d = Path(a.workdir).resolve()
    short = read_json(d / "short.json")
    if not short.get("title"):
        raise SystemExit("short.json에 title이 비어 있습니다.")
    title_no, start, end = short["title_no"], float(short["start"]), float(short["end"])
    cues = short["cues"]
    bad = [c for c in cues if not c.get("spoken", "").strip()]
    if bad:
        raise SystemExit(f"spoken이 빈 자막이 있습니다: {bad[:3]}")
    view_path, view = get_view(title_no)
    t_build = time.time()
    warm(".venv-cohere", "cohere_words")
    warm(".venv-qwen", "align_chunks", "fusealign")

    # The frame + title pass needs no cue times, so it downloads and encodes while the aligners run.
    base = d / "_base.mp4"
    base_err: list[BaseException] = []

    def _base() -> None:
        try:
            render_short.render_base(view_path, start, end, short["title"],
                                     short.get("credit") or credit_of(view), base)
        except BaseException as e:  # re-raised in the main thread
            base_err.append(e)
    base_job = threading.Thread(target=_base, daemon=True)
    base_job.start()

    print("[1/4] 오디오 자르기")
    wav = cut_audio(d, view_path, view, start, end)
    total = sf.info(wav).duration
    spoken = " ".join(c["spoken"].strip() for c in cues)
    (d / "spoken.txt").write_text(spoken, encoding="utf-8")
    write_json(d / "cues.json", [{"display": c["display"], "spoken": c["spoken"].strip()} for c in cues])

    print("[2/4] Cohere 시간 맞추기 (주 모델)")
    run([venv_python(".venv-cohere"), HERE / "cohere_words.py", "align", wav, d / "spoken.txt",
         d / "align_cohere.json"])
    words = read_json(d / "align_cohere.json")["words"]
    if len(words) != len(spoken.split()):
        raise SystemExit(f"Cohere가 {len(spoken.split())}단어 중 {len(words)}단어만 맞췄습니다: "
                         f"{read_json(d / 'align_cohere.json').get('unaligned')}  spoken을 확인하세요.")

    print("[3/4] FuseAlign 교차 확인")
    audio, _ = sf.read(wav, dtype="float32")
    parts, offsets = {}, {}
    for k, (t0, t1, idx) in enumerate(check_chunks(cues, words, total), 1):
        name = f"part_{k}.wav"
        sf.write(d / name, audio[int(t0 * SR):int(t1 * SR)], SR)
        parts[name] = " ".join(cues[i]["spoken"].strip() for i in idx)
        offsets[name] = round(t0, 3)
    write_json(d / "parts.json", parts)
    write_json(d / "offsets.json", offsets)
    qwen = venv_python(".venv-qwen")
    run([qwen, HERE / "align_chunks.py", "fusealign", d / "parts.json", d / "align_fusealign.json"])

    timed = d / "cues_timed.json"
    checks = [d / "align_fusealign.json"]
    cue_timing.main(d / "cues.json", d / "align_cohere.json", timed, d / "offsets.json", *checks)
    flagged = [c for c in read_json(timed) if c["flag"]]
    if flagged and not a.no_scicom:
        print(f"      {len(flagged)}개 자막에서 Cohere와 FuseAlign이 0.3초 넘게 어긋남 -> Scicom 세 번째 투표")
        run([qwen, HERE / "align_chunks.py", "scicom", d / "parts.json", d / "align_scicom.json"])
        checks.append(d / "align_scicom.json")
        cue_timing.main(d / "cues.json", d / "align_cohere.json", timed, d / "offsets.json", *checks)
        flagged = [c for c in read_json(timed) if c["flag"]]

    print("[4/4] 렌더링")
    t_wait = time.time()
    base_job.join()
    if base_err:
        raise base_err[0]
    waited = time.time() - t_wait
    out = SHORTS / f"short_{title_no}_{int(start)}-{int(end)}.mp4"
    # The cues were timed on wav. If the video's sound sits elsewhere (another rendition of the VOD), cut the video
    # again at the matching place, so the frames, the sound and the subtitles all start where the proofreading did.
    lag = audio_lag(base, wav)
    if abs(lag) >= 0.08:
        print(f"      영상 소리가 정렬한 소리와 {abs(lag):.2f}초 어긋나 있어 영상을 다시 자릅니다")
        render_short.render_base(view_path, start + lag, end + lag, short["title"],
                                 short.get("credit") or credit_of(view), base)
        left = audio_lag(base, wav)
        if abs(left) >= 0.08:
            raise SystemExit(f"다시 잘라도 {left:+.2f}초 어긋납니다. 영상 소스를 확인하세요.")
    render_short.finish(base, timed, out, end - start)
    base.unlink(missing_ok=True)
    print(f"빌드 {time.time() - t_build:.0f}초 (영상 준비를 기다린 시간 {waited:.0f}초)")
    if flagged:
        print(f"\n귀로 확인할 자막 {len(flagged)}개:")
        for c in flagged:
            print(f"  {c['start']:6.2f}s  {c['fixed']}  (Cohere {c['s']}, 확인 {c['check_starts']})")
    else:
        print("\n모든 자막이 두 모델 이상 일치했습니다.")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("peaks")
    s.add_argument("title_no", type=int)
    s.add_argument("--top", type=int, default=20)
    s = sub.add_parser("draft")
    s.add_argument("title_no", type=int)
    s.add_argument("start", type=float)
    s.add_argument("end", type=float)
    s.add_argument("--name")
    s.add_argument("--asr", default="whisper_large_v3")
    s = sub.add_parser("build")
    s.add_argument("workdir")
    s.add_argument("--no-scicom", action="store_true")
    a = p.parse_args()
    {"peaks": cmd_peaks, "draft": cmd_draft, "build": cmd_build}[a.cmd](a)


if __name__ == "__main__":
    main()
