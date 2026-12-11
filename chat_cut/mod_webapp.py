from __future__ import annotations

import asyncio
import json
import pickle
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from .chat_filter import should_skip
from .moderation_db import (
    count_labels,
    get_raw_chat_message,
    get_raw_chat_review,
    get_streamer_moderation_policy,
    get_streamer_rules,
    init_moderation_db,
    mark_raw_chat_caution,
    mark_raw_chat_labeled,
    set_streamer_moderation_policy,
    upsert_raw_chat_review,
    upsert_streamer_rules,
)
from .moderation_pipeline import ModerationConfig, ModerationPipeline, _insert_training_label, resolve_config
from .soop import extract_soop_bj_id, looks_like_soop_broadcast_url


ROOT_DIR = Path(__file__).resolve().parent.parent
WEB_MOD_DIR = ROOT_DIR / "web_mod"
DB_PATH = ROOT_DIR / "data" / "moderation.db"
MODEL_DIR = ROOT_DIR / "models" / "moderation"
KC_MODEL_ROOTS = (
    ROOT_DIR / "models" / "kcelectra_current_only_20260831",
    ROOT_DIR / "models" / "kcelectra_clean_extension_20260828",
    ROOT_DIR / "models" / "model_compare_20260827" / "kcelectra",
)
REPLAY_MIN_ID = 96049
REPLAY_MAX_ID = 106632
REPLAY_MODEL_RUN_ID = "20260831T094204Z"
REPLAY_INFERENCE_SECONDS = 28.653901
PLAYER_REVIEW_REPORT = ROOT_DIR / "reports" / "player_disparagement_review_2026-08-25.md"
MODERATION_PRESETS = {
    "permissive": 0.90,
    "clean": 0.70,
}


def _load_player_review_candidates() -> tuple[dict[int, str], str]:
    """보고서에서 수동 확정이 필요한 선수비하 후보와 생성 시각을 읽는다."""
    if not PLAYER_REVIEW_REPORT.exists():
        return {}, ""

    text = PLAYER_REVIEW_REPORT.read_text(encoding="utf-8")
    start = text.find("## 기존 `manual_ok`에서 다시 잡힌 선수비하")
    end = text.find("## 문맥을 함께 봐야 하는 표현")
    if start < 0 or end < 0 or end <= start:
        return {}, ""

    candidates: dict[int, str] = {}
    row_pattern = re.compile(r"^\|\s*(\d+)\s*\|.*?\|\s*(.*?)\s*\|\s*$")
    for line in text[start:end].splitlines():
        match = row_pattern.match(line)
        if match:
            candidates[int(match.group(1))] = match.group(2)

    report_created_at = datetime.fromtimestamp(
        PLAYER_REVIEW_REPORT.stat().st_mtime,
        tz=timezone.utc,
    ).isoformat()
    return candidates, report_created_at


PLAYER_REVIEW_CANDIDATES, PLAYER_REVIEW_CREATED_AT = _load_player_review_candidates()

app = FastAPI(title="ChatMod")
app.mount("/mod-static", StaticFiles(directory=str(WEB_MOD_DIR / "static")), name="mod-static")
templates = Jinja2Templates(directory=str(WEB_MOD_DIR / "templates"))

init_moderation_db(DB_PATH)


# ── 채널 상태 인메모리 ──

@dataclass
class ChannelState:
    streamer_id: str
    broadcast_url: str = ""
    rules_text: str = ""
    banned_words_text: str = ""
    moderation_mode: str = "permissive"
    threshold: float = MODERATION_PRESETS["permissive"]
    running: bool = False
    _thread: threading.Thread | None = field(default=None, repr=False)
    _stop_event: threading.Event = field(default_factory=threading.Event, repr=False)
    _event_queue: asyncio.Queue = field(default_factory=asyncio.Queue, repr=False)

    def stop(self) -> None:
        self._stop_event.set()
        self.running = False

    def is_stop_requested(self) -> bool:
        return self._stop_event.is_set()


_channels: dict[str, ChannelState] = {}
_clean_chat_models: dict[str, object] = {}
_clean_chat_model_paths: dict[str, Path] = {}
_clean_chat_model_lock = threading.Lock()
_clean_chat_inference_lock = threading.Lock()


def _find_latest_kcelectra_run(streamer_id: str) -> Path:
    candidates: list[Path] = []
    for root in KC_MODEL_ROOTS:
        streamer_root = root / streamer_id
        if not streamer_root.exists():
            continue
        candidates.extend(path.parent for path in streamer_root.glob("*/moderation_config.json"))
    if not candidates:
        raise FileNotFoundError(f"{streamer_id} KcELECTRA 모델을 찾을 수 없습니다")
    return max(candidates, key=lambda path: (path.stat().st_mtime_ns, path.name))


def _get_clean_chat_classifier(streamer_id: str):
    with _clean_chat_model_lock:
        classifier = _clean_chat_models.get(streamer_id)
        if classifier is not None:
            return classifier
        from .ax_moderation import AXModerationClassifier

        run_dir = _find_latest_kcelectra_run(streamer_id)
        classifier = AXModerationClassifier(run_dir, device="auto")
        _clean_chat_models[streamer_id] = classifier
        _clean_chat_model_paths[streamer_id] = run_dir
        return classifier


def _predict_clean_chat_rows(streamer_id: str, rows: list[dict], threshold: float) -> dict:
    started = time.perf_counter()
    classifier = _get_clean_chat_classifier(streamer_id)
    with _clean_chat_inference_lock:
        predictions = classifier.predict_batch([row["message"] for row in rows])
    latency_ms = (time.perf_counter() - started) * 1000.0
    items = []
    for row, prediction in zip(rows, predictions):
        score = float(prediction["block_probability"])
        items.append(
            {
                **row,
                "block_probability": round(score, 6),
                "decision": "hide" if score >= threshold else "show",
            }
        )
    run_dir = _clean_chat_model_paths[streamer_id]
    return {
        "items": items,
        "latency_ms": round(latency_ms, 3),
        "threshold": threshold,
        "model": "KcELECTRA",
        "run_id": run_dir.name,
    }


def _load_channels_from_db() -> None:
    """앱 시작 시 DB에서 채널 목록 복원"""
    import sqlite3
    try:
        conn = sqlite3.connect(str(DB_PATH))
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT DISTINCT streamer_id FROM streamer_rules").fetchall()
        for row in rows:
            sid = row["streamer_id"]
            rules_text, banned_words = get_streamer_rules(DB_PATH, sid)
            moderation_mode, threshold = get_streamer_moderation_policy(DB_PATH, sid)
            _channels[sid] = ChannelState(
                streamer_id=sid,
                rules_text=rules_text,
                banned_words_text="\n".join(banned_words),
                moderation_mode=moderation_mode,
                threshold=threshold,
            )
        conn.close()
    except Exception:
        pass


_load_channels_from_db()
_channels.setdefault("global", ChannelState(streamer_id="global"))


def _run_pipeline(ch: ChannelState) -> None:
    """백그라운드 스레드에서 ModerationPipeline 실행"""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    def on_flag(user_id: str, message: str, score: float) -> None:
        try:
            ch._event_queue.put_nowait({
                "type": "chat",
                "user_id": user_id,
                "message": message,
                "decision": "flag",
                "score": round(score, 3),
                "tier": "local_model",
            })
        except Exception:
            pass

    def on_ban(user_id: str, nickname: str, action: str) -> None:
        try:
            ch._event_queue.put_nowait({
                "type": "ban",
                "action": action,
                "target_user_id": user_id,
                "target_nickname": nickname,
            })
        except Exception:
            pass

    def on_chat(user_id: str, message: str) -> None:
        try:
            ch._event_queue.put_nowait({
                "type": "chat",
                "user_id": user_id,
                "message": message,
                "decision": "raw",  # 분류 안 함, 그냥 표시용
                "score": 0.0,
                "tier": "raw",
            })
        except Exception:
            pass

    # BJ ID만으로 현재 방송 자동 추출 (방송번호 매번 바뀌어도 OK)
    config = ModerationConfig(
        broadcast_url=f"https://play.sooplive.co.kr/{ch.streamer_id}",
        streamer_id=ch.streamer_id,
        db_path=DB_PATH,
        model_dir=MODEL_DIR,
        flag_threshold=ch.threshold,
        collect_only=True,
        stop_requested=ch.is_stop_requested,
        on_flag=on_flag,
        on_ban=on_ban,
        on_chat=on_chat,
        log_fn=lambda msg: print(f"[{ch.streamer_id}] {msg}"),
    )

    try:
        loop.run_until_complete(ModerationPipeline(resolve_config(config)).run())
    finally:
        loop.close()
        ch.running = False


# ── HELPERS ──

def _get_stats(streamer_id: str) -> dict:
    counts = count_labels(DB_PATH, streamer_id)
    ng = counts.get(1, 0)
    ok = counts.get(0, 0)
    model_path = MODEL_DIR / f"{streamer_id}.pkl"

    import sqlite3
    conn = sqlite3.connect(str(DB_PATH))
    today = date.today().isoformat()
    today_preds = conn.execute(
        "SELECT COUNT(*) FROM prediction_log WHERE streamer_id=? AND created_at LIKE ?",
        (streamer_id, f"{today}%"),
    ).fetchone()[0]
    tp = conn.execute(
        "SELECT COUNT(*) FROM feedback_log WHERE actual_action='ban'",
    ).fetchone()[0]
    fp = conn.execute(
        "SELECT COUNT(*) FROM feedback_log WHERE actual_action='fp_timeout'",
    ).fetchone()[0]
    api_cnt = conn.execute(
        "SELECT COUNT(*) FROM prediction_log WHERE streamer_id=? AND tier='claude_api'",
        (streamer_id,),
    ).fetchone()[0]
    total_cnt = conn.execute(
        "SELECT COUNT(*) FROM prediction_log WHERE streamer_id=?",
        (streamer_id,),
    ).fetchone()[0]
    caution = conn.execute(
        "SELECT COUNT(*) FROM raw_chat_messages WHERE streamer_id=? AND moderation_level='caution'",
        (streamer_id,),
    ).fetchone()[0]
    conn.close()

    api_pct = round(api_cnt / total_cnt * 100) if total_cnt else 0
    return {
        "ng": ng, "ok": ok,
        "caution": caution,
        "model_ready": model_path.exists(),
        "today_predictions": today_preds,
        "tp": tp, "fp": fp,
        "api_pct": api_pct,
    }


def _render(request: Request, streamer_id: str | None = None, tab: str = "settings") -> HTMLResponse:
    channels = list(_channels.values())
    selected = _channels.get(streamer_id) if streamer_id else None
    stats = _get_stats(streamer_id) if streamer_id else {}
    return templates.TemplateResponse("index.html", {
        "request": request,
        "channels": channels,
        "selected": selected,
        "tab": tab,
        "stats": stats,
    })


# ── ROUTES ──

@app.get("/", response_class=HTMLResponse)
async def root(request: Request):
    return _render(request)


@app.get("/channel/{streamer_id}", response_class=HTMLResponse)
async def channel_page(request: Request, streamer_id: str, tab: str = "settings"):
    if streamer_id not in _channels:
        raise HTTPException(404)
    return _render(request, streamer_id, tab)


@app.post("/channel/add")
async def channel_add(
    broadcast_url: str = Form(...),
    rules_text: str = Form(""),
):
    if not looks_like_soop_broadcast_url(broadcast_url):
        raise HTTPException(400, "SOOP 방송 URL이 아닙니다")
    streamer_id = extract_soop_bj_id(broadcast_url)
    if streamer_id not in _channels:
        banned_words: list[str] = []
        upsert_streamer_rules(DB_PATH, streamer_id, rules_text, banned_words)
        _channels[streamer_id] = ChannelState(
            streamer_id=streamer_id,
            broadcast_url=broadcast_url,
            rules_text=rules_text,
        )
    return RedirectResponse(f"/channel/{streamer_id}", status_code=303)


@app.post("/channel/{streamer_id}/rules")
async def channel_save_rules(
    streamer_id: str,
    rules_text: str = Form(""),
    banned_words: str = Form(""),
):
    if streamer_id not in _channels:
        raise HTTPException(404)
    ch = _channels[streamer_id]
    ch.rules_text = rules_text
    ch.banned_words_text = banned_words
    words = [w.strip() for w in banned_words.splitlines() if w.strip()]
    upsert_streamer_rules(DB_PATH, streamer_id, rules_text, words)
    return RedirectResponse(f"/channel/{streamer_id}?tab=settings", status_code=303)


class ThresholdBody(BaseModel):
    threshold: float


class RawLabelBody(BaseModel):
    label: int | None = None
    level: str | None = None


class RawReviewBody(BaseModel):
    decision: str
    categories: list[str] | None = None
    reason: str = ""


class ModerationPolicyBody(BaseModel):
    mode: str


class RawBulkLabelBody(BaseModel):
    label: int
    raw_ids: list[int] | None = None
    ai_label: str | None = None
    only_unlabeled: bool = True
    safe_ok_only: bool = False
    dry_run: bool = False


OK_RISK_PATTERNS = (
    "무관",
    "퇴물",
    "범인",
    "먹튀",
    "버스",
    "벤치",
    "역겹",
    "롤대남",
    "젠첩",
    "응줌",
    "팬덤",
    "쳐발",
    "수준",
    "명제",
    "ㅁㄷㅊㅇ",
    "미드차이",
    "보약",
    "쫄튀",
    "던지",
    "던짐",
    "못하",
    "버렸",
    "개팸",
    "개그맨",
    "무료눈깔",
    "얼평",
    "돼지",
    "오크",
    "틀딱",
    "장애",
    "병신",
    "ㅂㅅ",
    "버러지",
    "러지",
    "애미",
    "느금",
    "죽어",
    "자살",
)


def _is_safe_ok_candidate(message: str, ai_label: str | None, ai_reason: str | None) -> bool:
    if ai_label != "ok":
        return False
    text = message.strip()
    if len(text) < 2:
        return False
    lowered = text.lower()
    if any(pattern in lowered for pattern in OK_RISK_PATTERNS):
        return False
    reason = ai_reason or ""
    if "비하" in reason or "조롱" in reason or "분탕" in reason:
        return False
    return True


def _model_test_rows(
    streamer_id: str,
    min_id: int,
    threshold: float,
    limit: int,
    sample_limit: int,
) -> dict:
    model_path = MODEL_DIR / f"{streamer_id}.pkl"
    if not model_path.exists():
        raise HTTPException(404, "model not found")

    import sqlite3
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT id, user_id, message, created_at
        FROM raw_chat_messages
        WHERE streamer_id = ? AND id > ? AND label IS NULL
        ORDER BY id DESC
        LIMIT ?
        """,
        (streamer_id, min_id, sample_limit),
    ).fetchall()
    conn.close()
    rows = list(reversed(rows))

    with open(model_path, "rb") as f:
        pipeline = pickle.load(f)
    classes = list(pipeline.classes_)
    pos_idx = classes.index(1)
    messages = [row["message"] for row in rows]
    scores = pipeline.predict_proba(messages)[:, pos_idx] if messages else []

    items = []
    counts = {0.9: 0, 0.8: 0, 0.7: 0, 0.6: 0, 0.5: 0}
    for row, score_value in zip(rows, scores):
        score = float(score_value)
        for key in counts:
            if score >= key:
                counts[key] += 1
        if score < threshold:
            continue
        message = row["message"]
        risk = any(pattern in message for pattern in OK_RISK_PATTERNS)
        low_context = should_skip(message) or (len(message.strip()) <= 4 and not risk)
        if low_context:
            kind = "맥락필요"
        elif risk:
            kind = "낫굿후보"
        else:
            kind = "검토후보"
        items.append({
            "id": row["id"],
            "user_id": row["user_id"],
            "message": message,
            "created_at": row["created_at"],
            "score": round(score, 3),
            "kind": kind,
            "risk": risk,
            "low_context": low_context,
        })

    items.sort(key=lambda item: item["score"], reverse=True)
    limited = items[:limit]
    return {
        "total": len(rows),
        "sample_limit": sample_limit,
        "threshold": threshold,
        "counts": {
            "ge_09": counts[0.9],
            "ge_08": counts[0.8],
            "ge_07": counts[0.7],
            "ge_06": counts[0.6],
            "ge_05": counts[0.5],
        },
        "matched": len(items),
        "shown": len(limited),
        "risk_matched": sum(1 for item in items if item["risk"] and not item["low_context"]),
        "low_context": sum(1 for item in items if item["low_context"]),
        "items": limited,
    }


def _set_raw_training_label(raw: dict, label: int) -> None:
    _set_raw_moderation_level(raw, "block" if label == 1 else "allow")


def _set_raw_moderation_level(raw: dict, level: str) -> None:
    if level not in {"allow", "caution", "block"}:
        raise ValueError("invalid moderation level")
    # Automated safe-OK confirmations are training labels too.  If the user
    # later overrides one in the review UI, remove that stale label before
    # inserting the manual decision.
    old_sources = ("manual_ok", "manual_ng", "codex_safe_ok")
    old_global_sources = tuple(f"{s}:{raw['streamer_id']}" for s in old_sources)

    import sqlite3
    conn = sqlite3.connect(str(DB_PATH))
    try:
        conn.execute(
            """
            DELETE FROM labeled_messages
            WHERE streamer_id = ?
              AND COALESCE(user_id, '') = COALESCE(?, '')
              AND message = ?
              AND source IN (?, ?, ?)
            """,
            (raw["streamer_id"], raw["user_id"], raw["message"], *old_sources),
        )
        conn.execute(
            """
            DELETE FROM labeled_messages
            WHERE streamer_id = 'global'
              AND COALESCE(user_id, '') = COALESCE(?, '')
              AND message = ?
              AND source IN (?, ?, ?)
            """,
            (raw["user_id"], raw["message"], *old_global_sources),
        )
        conn.commit()
    finally:
        conn.close()

    if level == "caution":
        mark_raw_chat_caution(DB_PATH, int(raw["id"]))
        return

    label = 1 if level == "block" else 0
    source = "manual_ng" if label == 1 else "manual_ok"
    _insert_training_label(
        DB_PATH,
        streamer_id=raw["streamer_id"],
        user_id=raw["user_id"],
        message=raw["message"],
        label=label,
        source=source,
        ts=float(raw["ts"]),
    )
    mark_raw_chat_labeled(DB_PATH, int(raw["id"]), label, source)


def _save_web_raw_review(
    raw_id: int,
    decision: str,
    categories: list[str] | None = None,
    reason: str = "",
) -> None:
    existing = get_raw_chat_review(DB_PATH, raw_id)
    if categories is None:
        categories = []
        if existing and existing.get("categories"):
            try:
                parsed = json.loads(str(existing["categories"]))
                if isinstance(parsed, list):
                    categories = [str(item) for item in parsed]
            except (TypeError, ValueError):
                categories = []
    categories = [str(item).strip() for item in categories if str(item).strip()]
    if not categories and decision != "normal":
        categories = ["manual_review"]

    severity = "none" if decision == "normal" else "medium"
    if decision == "hold":
        severity = "low"
    saved_reason = reason.strip()
    if not saved_reason and existing:
        saved_reason = str(existing.get("reason") or "").strip()
    if not saved_reason:
        saved_reason = "웹 사용자 확정" if decision != "hold" else "웹 사용자 보류"

    upsert_raw_chat_review(
        DB_PATH,
        raw_id=raw_id,
        categories=categories,
        severity=severity,
        confidence=1.0,
        decision=decision,
        reason=saved_reason,
        reviewer="web_user",
    )


@app.post("/channel/{streamer_id}/threshold")
async def channel_save_threshold(streamer_id: str, body: ThresholdBody):
    if streamer_id not in _channels:
        raise HTTPException(404)
    threshold = max(0.5, min(0.99, body.threshold))
    _channels[streamer_id].threshold = threshold
    _channels[streamer_id].moderation_mode = "custom"
    set_streamer_moderation_policy(DB_PATH, streamer_id, "custom", threshold)
    return {"ok": True}


@app.post("/channel/{streamer_id}/policy")
async def channel_save_policy(streamer_id: str, body: ModerationPolicyBody):
    if streamer_id not in _channels:
        raise HTTPException(404)
    if body.mode not in MODERATION_PRESETS:
        raise HTTPException(400, "invalid moderation mode")
    threshold = MODERATION_PRESETS[body.mode]
    ch = _channels[streamer_id]
    ch.moderation_mode = body.mode
    ch.threshold = threshold
    set_streamer_moderation_policy(DB_PATH, streamer_id, body.mode, threshold)
    return {"ok": True, "mode": body.mode, "threshold": threshold}


@app.post("/channel/{streamer_id}/start")
async def channel_start(streamer_id: str):
    if streamer_id not in _channels:
        raise HTTPException(404)
    ch = _channels[streamer_id]
    if ch.running:
        return RedirectResponse(f"/channel/{streamer_id}", status_code=303)
    ch._stop_event.clear()
    ch.running = True
    ch._thread = threading.Thread(target=_run_pipeline, args=(ch,), daemon=True)
    ch._thread.start()
    return RedirectResponse(f"/channel/{streamer_id}?tab=monitor", status_code=303)


@app.post("/channel/{streamer_id}/stop")
async def channel_stop(streamer_id: str):
    if streamer_id not in _channels:
        raise HTTPException(404)
    _channels[streamer_id].stop()
    return RedirectResponse(f"/channel/{streamer_id}", status_code=303)


@app.post("/channel/{streamer_id}/delete")
async def channel_delete(streamer_id: str):
    if streamer_id in _channels:
        _channels[streamer_id].stop()
        del _channels[streamer_id]
    return RedirectResponse("/", status_code=303)


@app.get("/channel/{streamer_id}/api/decisions")
async def api_decisions(streamer_id: str, limit: int = 100):
    """판단 내역 + 실제 결과 조인"""
    if streamer_id not in _channels:
        raise HTTPException(404)
    import sqlite3
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT
            p.id, p.user_id, p.message, p.tier, p.score, p.decision,
            strftime('%m/%d %H:%M', p.created_at) as created_at,
            f.actual_action as actual
        FROM prediction_log p
        LEFT JOIN feedback_log f ON f.prediction_id = p.id
        WHERE p.streamer_id = ?
        ORDER BY p.id DESC LIMIT ?
        """,
        (streamer_id, limit),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.get("/channel/{streamer_id}/api/blacklist")
async def api_blacklist(streamer_id: str):
    """강퇴/채금 목록 + 직전 채팅"""
    if streamer_id not in _channels:
        raise HTTPException(404)
    import sqlite3
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT
            m.target_user_id, m.target_nickname, m.action,
            strftime('%m/%d %H:%M', m.created_at) as created_at,
            (
                SELECT l.message FROM labeled_messages l
                WHERE l.streamer_id = m.streamer_id
                  AND l.user_id = m.target_user_id
                  AND l.label = 1
                ORDER BY l.ts DESC LIMIT 1
            ) as last_message
        FROM moderation_log m
        WHERE m.streamer_id = ?
        ORDER BY m.ts DESC
        """,
        (streamer_id,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.get("/channel/{streamer_id}/api/labels")
async def api_labels(streamer_id: str, limit: int = 200):
    """학습 라벨 데이터: 어떤 채팅이 OK/NG로 들어갔는지 확인."""
    if streamer_id not in _channels:
        raise HTTPException(404)
    import sqlite3
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT
            id, user_id, message, label, source,
            strftime('%m/%d %H:%M', created_at) as created_at
        FROM labeled_messages
        WHERE streamer_id = ?
        ORDER BY id DESC LIMIT ?
        """,
        (streamer_id, limit),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.get("/channel/{streamer_id}/api/raw-chats")
async def api_raw_chats(
    streamer_id: str,
    limit: int = 300,
    unlabeled: bool = False,
    label_state: str = "",
    ai_label: str = "",
    review_state: str = "",
):
    """수집된 전체 채팅 원본."""
    if streamer_id not in _channels:
        raise HTTPException(404)
    if not label_state and unlabeled:
        label_state = "unlabeled"
    if label_state not in {"", "all", "unlabeled", "good", "caution", "bad", "player_review"}:
        raise HTTPException(400, "invalid label_state")
    if ai_label not in {"", "all", "ok", "ng", "ambiguous", "none"}:
        raise HTTPException(400, "invalid ai_label")
    if review_state not in {
        "", "all", "reviewed", "unreviewed", "normal", "caution", "block", "hold"
    }:
        raise HTTPException(400, "invalid review_state")
    import sqlite3
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    where = "WHERE m.streamer_id = ?"
    params: list[object] = [streamer_id]
    if label_state == "unlabeled":
        where += " AND m.moderation_level IS NULL"
    elif label_state == "good":
        where += " AND m.moderation_level = 'allow'"
    elif label_state == "caution":
        where += " AND m.moderation_level = 'caution'"
    elif label_state == "bad":
        where += " AND m.moderation_level = 'block'"
    elif label_state == "player_review":
        candidate_ids = list(PLAYER_REVIEW_CANDIDATES)
        if not candidate_ids:
            return []
        placeholders = ",".join("?" for _ in candidate_ids)
        where += f" AND m.id IN ({placeholders})"
        params.extend(candidate_ids)
        # 재검수 시작 뒤 허용/주의/제재를 누른 항목은 검수 완료로 본다.
        where += " AND (m.labeled_at IS NULL OR m.labeled_at < ?)"
        params.append(PLAYER_REVIEW_CREATED_AT)
    if ai_label in {"ok", "ng", "ambiguous"}:
        where += " AND m.ai_label = ?"
        params.append(ai_label)
    elif ai_label == "none":
        where += " AND m.ai_label IS NULL"
    if review_state == "reviewed":
        where += " AND r.raw_id IS NOT NULL"
    elif review_state == "unreviewed":
        where += " AND r.raw_id IS NULL"
    elif review_state in {"normal", "caution", "block", "hold"}:
        where += " AND r.decision = ?"
        params.append(review_state)
    params.append(limit)
    rows = conn.execute(
        f"""
        SELECT
            m.id, m.user_id, m.message, m.label, m.label_source,
            m.moderation_level, m.ai_label, m.ai_reason,
            r.categories AS review_categories,
            r.severity AS review_severity,
            r.confidence AS review_confidence,
            r.decision AS review_decision,
            r.reason AS manual_review_reason,
            r.reviewer AS review_reviewer,
            strftime('%m/%d %H:%M', m.created_at) as created_at
        FROM raw_chat_messages m
        LEFT JOIN raw_chat_reviews r ON r.raw_id = m.id
        {where}
        ORDER BY m.id DESC LIMIT ?
        """,
        params,
    ).fetchall()
    conn.close()
    result = []
    for row in rows:
        item = dict(row)
        if label_state == "player_review":
            item["review_reason"] = PLAYER_REVIEW_CANDIDATES.get(item["id"], "선수비하 후보")
        result.append(item)
    return result


@app.get("/channel/{streamer_id}/api/clean-chat")
async def api_clean_chat(
    streamer_id: str,
    after_id: int = 0,
    limit: int = 64,
    threshold: float = 0.92,
):
    """새로 수집된 채팅을 KcELECTRA로 판정해 클린 피드용 결과를 반환한다."""
    if streamer_id not in _channels:
        raise HTTPException(404)
    after_id = max(0, after_id)
    limit = max(1, min(128, limit))
    threshold = max(0.5, min(0.99, threshold))

    import sqlite3
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        if after_id == 0:
            rows = conn.execute(
                """
                SELECT id, user_id, message, created_at
                FROM raw_chat_messages
                WHERE streamer_id = ?
                ORDER BY id DESC LIMIT ?
                """,
                (streamer_id, limit),
            ).fetchall()
            rows = list(reversed(rows))
        else:
            rows = conn.execute(
                """
                SELECT id, user_id, message, created_at
                FROM raw_chat_messages
                WHERE streamer_id = ? AND id > ?
                ORDER BY id ASC LIMIT ?
                """,
                (streamer_id, after_id, limit),
            ).fetchall()
    finally:
        conn.close()

    items = [dict(row) for row in rows]
    if not items:
        return {
            "items": [],
            "cursor": after_id,
            "latency_ms": 0.0,
            "threshold": threshold,
            "model": "KcELECTRA",
        }
    try:
        result = await asyncio.to_thread(_predict_clean_chat_rows, streamer_id, items, threshold)
    except FileNotFoundError as exc:
        raise HTTPException(503, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, f"KcELECTRA 실행 실패: {exc}") from exc
    result["cursor"] = int(items[-1]["id"])
    return result


@app.get("/channel/{streamer_id}/api/clean-chat-replay")
async def api_clean_chat_replay(
    streamer_id: str,
    after_id: int = REPLAY_MIN_ID - 1,
    limit: int = 128,
    threshold: float = 0.95,
):
    """Replay the held-out 2026-08-28 chat with its real KcELECTRA scores."""
    if streamer_id not in _channels:
        raise HTTPException(404)
    after_id = max(REPLAY_MIN_ID - 1, min(REPLAY_MAX_ID, after_id))
    limit = max(1, min(256, limit))
    threshold = max(0.5, min(0.99, threshold))

    import sqlite3
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT id, user_id, message, created_at, ai_label, ai_reason
            FROM raw_chat_messages
            WHERE streamer_id = ?
              AND id BETWEEN ? AND ?
              AND id > ?
              AND moderation_level IS NULL
            ORDER BY id ASC
            LIMIT ?
            """,
            (streamer_id, REPLAY_MIN_ID, REPLAY_MAX_ID, after_id, limit),
        ).fetchall()
        total = conn.execute(
            """
            SELECT COUNT(*) FROM raw_chat_messages
            WHERE streamer_id = ? AND id BETWEEN ? AND ? AND moderation_level IS NULL
            """,
            (streamer_id, REPLAY_MIN_ID, REPLAY_MAX_ID),
        ).fetchone()[0]
    finally:
        conn.close()

    items: list[dict] = []
    for row in rows:
        item = dict(row)
        score_match = re.search(r"p\(block\)=([0-9.]+)", str(item.get("ai_reason") or ""))
        score = float(score_match.group(1)) if score_match else (1.0 if item.get("ai_label") == "ng" else 0.0)
        items.append(
            {
                "id": int(item["id"]),
                "user_id": item.get("user_id"),
                "message": item["message"],
                "created_at": item.get("created_at"),
                "block_probability": round(score, 6),
                "decision": "hide" if score >= threshold else "show",
            }
        )

    cursor = int(items[-1]["id"]) if items else after_id
    return {
        "items": items,
        "cursor": cursor,
        "done": not items or cursor >= REPLAY_MAX_ID,
        "total": int(total),
        "threshold": threshold,
        "model": "KcELECTRA",
        "run_id": REPLAY_MODEL_RUN_ID,
        "inference_seconds": REPLAY_INFERENCE_SECONDS,
        "messages_per_second": round(total / REPLAY_INFERENCE_SECONDS, 3),
        "average_model_ms": round(REPLAY_INFERENCE_SECONDS * 1000.0 / max(1, total), 3),
    }


@app.get("/channel/{streamer_id}/api/model-test")
async def api_model_test(
    streamer_id: str,
    min_id: int = 16158,
    threshold: float = 0.70,
    limit: int = 200,
    sample_limit: int = 5000,
):
    """수동 라벨 미확정 raw 채팅에 현재 로컬 모델을 적용한 시연용 결과."""
    if streamer_id not in _channels:
        raise HTTPException(404)
    threshold = max(0.1, min(0.99, threshold))
    limit = max(1, min(500, limit))
    sample_limit = max(100, min(20000, sample_limit))
    return _model_test_rows(streamer_id, min_id, threshold, limit, sample_limit)


@app.post("/channel/{streamer_id}/api/raw-chats/{raw_id}/label")
async def api_label_raw_chat(streamer_id: str, raw_id: int, body: RawLabelBody):
    """원본 채팅을 수동 OK/NG 라벨로 승격."""
    if streamer_id not in _channels:
        raise HTTPException(404)
    level = body.level
    if level is None and body.label in (0, 1):
        level = "block" if body.label == 1 else "allow"
    if level not in {"allow", "caution", "block"}:
        raise HTTPException(400, "level must be allow, caution, or block")

    raw = get_raw_chat_message(DB_PATH, raw_id)
    if raw is None or raw["streamer_id"] != streamer_id:
        raise HTTPException(404)

    _set_raw_moderation_level(raw, level)
    review_decision = "normal" if level == "allow" else level
    _save_web_raw_review(raw_id, review_decision)
    return {"ok": True, "level": level}


@app.post("/channel/{streamer_id}/api/raw-chats/{raw_id}/manual-review")
async def api_manual_review_raw_chat(streamer_id: str, raw_id: int, body: RawReviewBody):
    """세부 검수 결과를 저장하고 확정 판정이면 실제 라벨에도 반영한다."""
    if streamer_id not in _channels:
        raise HTTPException(404)
    if body.decision not in {"normal", "caution", "block", "hold"}:
        raise HTTPException(400, "invalid review decision")

    raw = get_raw_chat_message(DB_PATH, raw_id)
    if raw is None or raw["streamer_id"] != streamer_id:
        raise HTTPException(404)

    if body.decision != "hold":
        level = "allow" if body.decision == "normal" else body.decision
        _set_raw_moderation_level(raw, level)
    _save_web_raw_review(raw_id, body.decision, body.categories, body.reason)
    return {"ok": True, "decision": body.decision}


@app.post("/channel/{streamer_id}/api/raw-chats/bulk-label")
async def api_bulk_label_raw_chats(streamer_id: str, body: RawBulkLabelBody):
    """현재 목록 또는 AI 라벨 조건에 맞는 원본 채팅을 일괄 OK/NG 확정."""
    if streamer_id not in _channels:
        raise HTTPException(404)
    if body.label not in (0, 1):
        raise HTTPException(400, "label must be 0 or 1")
    if body.ai_label is not None and body.ai_label not in {"ok", "ng", "ambiguous"}:
        raise HTTPException(400, "ai_label must be ok, ng, or ambiguous")

    import sqlite3
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    where = ["streamer_id = ?"]
    params: list[object] = [streamer_id]
    if body.raw_ids:
        placeholders = ",".join("?" for _ in body.raw_ids)
        where.append(f"id IN ({placeholders})")
        params.extend(body.raw_ids)
    if body.ai_label:
        where.append("ai_label = ?")
        params.append(body.ai_label)
    if body.only_unlabeled:
        where.append("label IS NULL")
    rows = conn.execute(
        f"""
        SELECT id, streamer_id, user_id, message, ts, ai_label, ai_reason
        FROM raw_chat_messages
        WHERE {' AND '.join(where)}
        ORDER BY id ASC
        """,
        params,
    ).fetchall()
    conn.close()

    if body.dry_run:
        safe_count = len(rows)
        if body.safe_ok_only:
            safe_count = sum(
                1 for row in rows
                if _is_safe_ok_candidate(row["message"], row["ai_label"], row["ai_reason"])
            )
        return {"ok": True, "matched": len(rows), "safe_matched": safe_count, "updated": 0}

    updated = 0
    for row in rows:
        if body.safe_ok_only and not _is_safe_ok_candidate(
            row["message"], row["ai_label"], row["ai_reason"]
        ):
            continue
        _set_raw_training_label(dict(row), body.label)
        _save_web_raw_review(
            int(row["id"]),
            "block" if body.label == 1 else "normal",
        )
        updated += 1
    return {"ok": True, "matched": len(rows), "updated": updated}


@app.get("/channel/{streamer_id}/events")
async def channel_events(streamer_id: str, request: Request):
    """SSE 엔드포인트 — 실시간 채팅 이벤트 스트리밍"""
    if streamer_id not in _channels:
        raise HTTPException(404)
    ch = _channels[streamer_id]

    from fastapi.responses import StreamingResponse

    async def event_stream() -> AsyncIterator[str]:
        yield "retry: 3000\n\n"
        while True:
            if await request.is_disconnected():
                break
            try:
                item = await asyncio.wait_for(ch._event_queue.get(), timeout=1.0)
                event_type = item.pop("type", "chat")
                yield f"event: {event_type}\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
            except asyncio.TimeoutError:
                yield ": heartbeat\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


def main() -> None:
    import uvicorn
    uvicorn.run("chat_cut.mod_webapp:app", host="0.0.0.0", port=8002)


if __name__ == "__main__":
    main()
