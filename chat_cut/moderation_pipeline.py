from __future__ import annotations

import asyncio
import hashlib
from collections import defaultdict, deque
from dataclasses import dataclass, field as dc_field
from pathlib import Path
from typing import Callable

from .chat_filter import should_skip
from .chat_ingest import websocket_events_with_moderation
from .classifier import TieredClassifier, _LocalModel
from .evaluator import evaluate_pipeline, is_new_better, time_based_split
from .models import ChatEvent, ModerationEvent
from .moderation_db import (
    get_banned_examples,
    get_recent_predictions,
    get_streamer_rules,
    get_training_rows,
    init_moderation_db,
    insert_labeled_message_once,
    insert_moderation_event,
    insert_raw_chat_message,
    log_feedback,
    log_prediction,
    mark_raw_chat_operator_block,
    upsert_streamer_rules,
)
from .soop import resolve_soop_live_endpoints


NORMAL_SAMPLE_RATIO = 2      # 제재 1건당 주변 정상 후보 2개만 보수적으로 라벨링
FP_TIMEOUT_SEC = 300.0
MAX_CONCURRENT_API = 10  # 동시 Gemini API 호출 최대 수
GLOBAL_STREAMER_ID = "global"
DEFAULT_OK_TO_NG_RATIO = 5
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


def _insert_training_label(
    db_path: Path,
    streamer_id: str,
    user_id: str | None,
    message: str,
    label: int,
    source: str,
    ts: float,
) -> None:
    insert_labeled_message_once(db_path, streamer_id, user_id, message, label, source, ts)
    if streamer_id != GLOBAL_STREAMER_ID:
        insert_labeled_message_once(
            db_path,
            GLOBAL_STREAMER_ID,
            user_id,
            message,
            label,
            f"{source}:{streamer_id}",
            ts,
        )


@dataclass(slots=True)
class TrainingResult:
    ok: bool
    pos: int
    neg: int
    message: str
    metrics: str = ""
    model_path: Path | None = None
    total_pos: int = 0
    total_neg: int = 0


@dataclass(slots=True)
class TrainingSelection:
    messages: list[str]
    labels: list[int]
    total_pos: int
    total_neg: int
    selected_pos: int
    selected_neg: int


def _normalise_training_text(message: str) -> str:
    return " ".join(message.strip().lower().split())


def _stable_training_hash(*parts: object) -> str:
    raw = "\x1f".join(str(part) for part in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _dedupe_training_rows(rows: list[dict]) -> list[dict]:
    seen: set[tuple[int, str]] = set()
    deduped: list[dict] = []
    for row in rows:
        key = (int(row["label"]), _normalise_training_text(str(row["message"])))
        if not key[1] or key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    return deduped


def _ok_quality_score(row: dict) -> int:
    message = _normalise_training_text(str(row["message"]))
    source = str(row.get("source") or "")
    score = 0

    if source.startswith("manual_ok"):
        score += 50
    elif source in {"normal", "fp_correction"} or source.startswith("normal"):
        score += 35
    elif (
        source.startswith("gemini_ok")
        or source.startswith("local_ok")
        or source.startswith("codex_safe_ok")
    ):
        score += 25
    else:
        score += 10

    length = len(message)
    if 4 <= length <= 80:
        score += 25
    elif 2 <= length <= 120:
        score += 10
    else:
        score -= 10

    if any(ch.isalnum() for ch in message):
        score += 10
    if should_skip(message):
        score -= 30
    return score


def _is_safe_ok_training_row(row: dict) -> bool:
    message = _normalise_training_text(str(row["message"]))
    if len(message) < 2:
        return False
    if any(pattern in message for pattern in OK_RISK_PATTERNS):
        return False
    source = str(row.get("source") or "")
    if source.startswith("manual_ng") or source.startswith("gemini_ng") or source.startswith("local_ng"):
        return False
    return True


def _select_training_data(
    rows: list[dict],
    ok_to_ng_ratio: int = DEFAULT_OK_TO_NG_RATIO,
) -> TrainingSelection:
    total_pos = sum(1 for row in rows if int(row["label"]) == 1)
    total_neg = sum(1 for row in rows if int(row["label"]) == 0)
    deduped = _dedupe_training_rows(rows)

    ng_rows = [row for row in deduped if int(row["label"]) == 1]
    ok_rows = [row for row in deduped if int(row["label"]) == 0]
    non_noise_ok = [
        row for row in ok_rows
        if not should_skip(str(row["message"])) and _is_safe_ok_training_row(row)
    ]
    if len(non_noise_ok) >= _LocalModel._MIN_PER_CLASS:
        ok_rows = non_noise_ok

    if ok_to_ng_ratio > 0 and ng_rows:
        target_ok = min(
            len(ok_rows),
            max(_LocalModel._MIN_PER_CLASS, len(ng_rows) * ok_to_ng_ratio),
        )
        if len(ok_rows) > target_ok:
            ranked_ok = sorted(
                ok_rows,
                key=lambda row: (
                    -_ok_quality_score(row),
                    _stable_training_hash(row.get("message"), row.get("source"), row.get("id")),
                ),
            )
            ok_rows = ranked_ok[:target_ok]

    selected = sorted(ng_rows + ok_rows, key=lambda row: (float(row["ts"]), int(row["id"])))
    messages = [str(row["message"]) for row in selected]
    labels = [int(row["label"]) for row in selected]
    return TrainingSelection(
        messages=messages,
        labels=labels,
        total_pos=total_pos,
        total_neg=total_neg,
        selected_pos=sum(1 for label in labels if label == 1),
        selected_neg=sum(1 for label in labels if label == 0),
    )


def train_moderation_model(
    db_path: Path,
    model_dir: Path,
    streamer_id: str,
    test_ratio: float = 0.2,
    ok_to_ng_ratio: int = DEFAULT_OK_TO_NG_RATIO,
) -> TrainingResult:
    selection = _select_training_data(get_training_rows(db_path, streamer_id), ok_to_ng_ratio)
    all_msgs = selection.messages
    all_labels = selection.labels
    pos = selection.selected_pos
    neg = selection.selected_neg

    if pos < _LocalModel._MIN_PER_CLASS or neg < _LocalModel._MIN_PER_CLASS:
        return TrainingResult(
            ok=False,
            pos=pos,
            neg=neg,
            total_pos=selection.total_pos,
            total_neg=selection.total_neg,
            message=(
                f"데이터 부족: 학습선정 NG={pos}, OK={neg}. "
                f"전체 라벨 NG={selection.total_pos}, OK={selection.total_neg}. "
                f"각각 최소 {_LocalModel._MIN_PER_CLASS}개 필요"
            ),
        )

    train_msgs, train_labels, test_msgs, test_labels = time_based_split(
        all_msgs,
        all_labels,
        test_ratio,
    )
    model = _LocalModel(streamer_id)
    if not model.train(train_msgs, train_labels):
        return TrainingResult(ok=False, pos=pos, neg=neg, message="학습 실패")

    metrics_text = ""
    if test_msgs and sum(test_labels) >= 2:
        metrics_text = str(evaluate_pipeline(model._pipeline, test_msgs, test_labels))

    model.save(model_dir)
    return TrainingResult(
        ok=True,
        pos=pos,
        neg=neg,
        total_pos=selection.total_pos,
        total_neg=selection.total_neg,
        message="모델 학습 완료",
        metrics=metrics_text,
        model_path=model_dir / f"{streamer_id}.pkl",
    )


@dataclass
class ModerationConfig:
    # broadcast_url 또는 ws_url+streamer_id 중 하나 필수
    broadcast_url: str = ""
    ws_url: str = ""
    streamer_id: str = ""
    db_path: Path = dc_field(default_factory=lambda: Path("data/moderation.db"))
    model_dir: Path = dc_field(default_factory=lambda: Path("models/moderation"))
    chat_no: str = ""
    ftk: str = ""
    retrain_every_n_bans: int = 10  # 제재 N건 쌓일 때마다 재학습
    ok_to_ng_ratio: int = DEFAULT_OK_TO_NG_RATIO
    user_buffer_size: int = 20
    flag_threshold: float = 0.85
    log_fn: Callable[[str], None] | None = None
    stop_requested: Callable[[], bool] | None = None
    # 실제 강퇴 실행 콜백 (나중에 SOOP 매니저 API 연동 시)
    on_flag: Callable[[str, str, float], None] | None = None
    on_ban: Callable[[str, str, str], None] | None = None  # user_id, nickname, action
    on_chat: Callable[[str, str], None] | None = None  # user_id, message (모든 채팅)
    collect_only: bool = False  # True면 Gemini 호출 없이 수집만


class ModerationPipeline:
    def __init__(self, config: ModerationConfig) -> None:
        self.config = config
        # user_id → deque[(ts, message)]
        self._user_buffer: dict[str, deque[tuple[float, str]]] = defaultdict(
            lambda: deque(maxlen=config.user_buffer_size)
        )
        # 최근 메시지 풀 (uid, ts, message)
        self._global_buffer: deque[tuple[str | None, float, str]] = deque(maxlen=500)
        # flag된 예측 추적: user_id → [(pred_id, ts, message)]
        self._pending_flags: dict[str, list[tuple[int, float, str]]] = defaultdict(list)
        self._moderated_users: set[str] = set()
        self._classifier: TieredClassifier | None = None
        self._last_trained_at_ban_count = 0  # 마지막 학습 시점의 강퇴 누적 수
        self._ban_count = 0
        self._api_semaphore = asyncio.Semaphore(MAX_CONCURRENT_API)

    def _log(self, msg: str) -> None:
        if self.config.log_fn:
            self.config.log_fn(msg)
        else:
            print(msg)

    def _stop_requested(self) -> bool:
        return bool(self.config.stop_requested and self.config.stop_requested())

    def _build_classifier(self) -> TieredClassifier:
        rules_text, banned_words = get_streamer_rules(
            self.config.db_path, self.config.streamer_id
        )
        banned_examples = get_banned_examples(self.config.db_path, self.config.streamer_id)
        return TieredClassifier(
            streamer_id=self.config.streamer_id,
            rules_text=rules_text,
            banned_words=banned_words,
            model_dir=self.config.model_dir,
            banned_examples=banned_examples,
        )

    def _handle_chat(self, event: ChatEvent, now: float) -> None:
        if event.user_id:
            self._user_buffer[event.user_id].append((now, event.message))
        self._global_buffer.append((event.user_id, now, event.message))
        insert_raw_chat_message(
            self.config.db_path,
            self.config.streamer_id,
            event.user_id,
            event.message,
            now,
        )

        # UI에 채팅 전송 (모드와 무관, 시각화용)
        if self.config.on_chat:
            self.config.on_chat(event.user_id or "", event.message)

        # 수집 전용 모드 → 분류 없이 버퍼만 유지
        if self.config.collect_only or self._classifier is None:
            return

        # Tier 0/1은 동기로 즉시 처리, API 필요하면 비동기 태스크로
        result = self._classifier.classify(event.message)

        if result.tier != "gemini_api":
            self._process_result(event, result, now)
        else:
            asyncio.create_task(self._async_classify(event, now))

    async def _async_classify(self, event: ChatEvent, now: float) -> None:
        async with self._api_semaphore:
            result = await self._classifier.gemini_classify_async(event.message)
        self._process_result(event, result, now)

    def _process_result(self, event: ChatEvent, result, now: float) -> None:
        pred_id = log_prediction(
            self.config.db_path,
            self.config.streamer_id,
            event.user_id,
            event.message,
            result.tier,
            result.score,
            result.decision,
            now,
        )

        if result.decision == "flag" and result.score >= self.config.flag_threshold:
            preview = event.message.strip().replace("\n", " ")[:60]
            self._log(
                f"[flag] tier={result.tier} score={result.score:.2f} "
                f"user={event.user_id or 'anon'} msg={preview}"
            )
            if event.user_id:
                self._pending_flags[event.user_id].append((pred_id, now, event.message))
            if self.config.on_flag:
                self.config.on_flag(event.user_id or "", event.message, result.score)

    def _handle_moderation(self, event: ModerationEvent, now: float) -> None:
        insert_moderation_event(self.config.db_path, self.config.streamer_id, event)
        self._ban_count += 1
        self._moderated_users.add(event.target_user_id)

        if self.config.on_ban:
            self.config.on_ban(event.target_user_id, event.target_nickname or "", event.action)

        # NG 라벨: 강퇴된 유저의 마지막 의미있는 채팅 1개만
        buffered = list(self._user_buffer.get(event.target_user_id, []))
        ng_saved = False
        for ts, msg in reversed(buffered):
            if should_skip(msg):
                continue
            _insert_training_label(
                self.config.db_path, self.config.streamer_id,
                event.target_user_id, msg, label=1, source=event.action, ts=ts,
            )
            raw_id = mark_raw_chat_operator_block(
                self.config.db_path,
                self.config.streamer_id,
                event.target_user_id,
                msg,
                ts,
                event.action,
            )
            ng_saved = True
            raw_status = f"RAW={raw_id}" if raw_id is not None else "RAW 연결 실패"
            self._log(
                f"[label] NG user={event.target_user_id} msg={msg[:40]} "
                f"| {raw_status} | 누적 강퇴 {self._ban_count}건"
            )
            break

        if not ng_saved:
            self._log(f"[label] skip (의미있는 직전 채팅 없음) user={event.target_user_id}")

        # OK 라벨: 다른 유저들의 의미있는 채팅 NORMAL_SAMPLE_RATIO개
        saved = 0
        for uid, ts, msg in reversed(self._global_buffer):
            if saved >= NORMAL_SAMPLE_RATIO:
                break
            if uid == event.target_user_id or (uid is not None and uid in self._moderated_users):
                continue
            if should_skip(msg):
                continue
            _insert_training_label(
                self.config.db_path, self.config.streamer_id,
                uid, msg, label=0, source="normal", ts=ts,
            )
            saved += 1

        # 피드백: flag 예측이 맞았는지 확인
        pending = self._pending_flags.pop(event.target_user_id, [])
        for pred_id, _ts, _msg in pending:
            log_feedback(self.config.db_path, pred_id, actual_action="ban", ts=now)
        if pending:
            self._log(f"[feedback] TP x{len(pending)} user={event.target_user_id}")

    def _collect_fp_feedback(self, now: float) -> None:
        """일정 시간 지난 flag 예측 중 강퇴 없었던 것 → FP로 처리"""
        for user_id, items in list(self._pending_flags.items()):
            expired = [(pid, ts, msg) for pid, ts, msg in items if now - ts > FP_TIMEOUT_SEC]
            remaining = [(pid, ts, msg) for pid, ts, msg in items if now - ts <= FP_TIMEOUT_SEC]
            for pred_id, ts, msg in expired:
                log_feedback(self.config.db_path, pred_id, actual_action="fp_timeout", ts=now)
                # FP → 정상 라벨로 학습
                _insert_training_label(
                    self.config.db_path, self.config.streamer_id,
                    user_id, msg, label=0, source="fp_correction", ts=ts,
                )
            if expired:
                self._log(f"[feedback] FP x{len(expired)} user={user_id}")
            if remaining:
                self._pending_flags[user_id] = remaining
            else:
                self._pending_flags.pop(user_id, None)

    def _maybe_retrain(self) -> None:
        new_bans = self._ban_count - self._last_trained_at_ban_count
        if new_bans < self.config.retrain_every_n_bans:
            return
        self._last_trained_at_ban_count = self._ban_count

        selection = _select_training_data(
            get_training_rows(self.config.db_path, self.config.streamer_id),
            self.config.ok_to_ng_ratio,
        )
        self._log(
            "[train] labeled: "
            f"전체 NG={selection.total_pos} OK={selection.total_neg} / "
            f"학습선정 NG={selection.selected_pos} OK={selection.selected_neg} "
            f"(OK:NG={self.config.ok_to_ng_ratio}:1)"
        )

        if selection.selected_pos < _LocalModel._MIN_PER_CLASS or selection.selected_neg < _LocalModel._MIN_PER_CLASS:
            self._log("[train] 데이터 부족, 건너뜀")
            # 분류기는 Claude API만 사용하도록 재구성
            self._classifier = self._build_classifier()
            return

        # ── 시간 기반 80/20 분할 ──
        all_msgs, all_labels = selection.messages, selection.labels
        train_msgs, train_labels, test_msgs, test_labels = time_based_split(all_msgs, all_labels, 0.2)

        if sum(test_labels) < 2:
            self._log(f"[train] 검증셋 양성 부족 (n_pos={sum(test_labels)}), 평가 없이 학습만")
            test_msgs, test_labels = [], []

        # ── 새 모델 학습 ──
        new_local = _LocalModel(self.config.streamer_id)
        ok = new_local.train(train_msgs, train_labels)
        if not ok:
            self._log("[train] 학습 실패 (데이터 부족)")
            return

        # ── 평가 + 비교 ──
        if test_msgs:
            new_metrics = evaluate_pipeline(new_local._pipeline, test_msgs, test_labels)
            old_metrics = None
            current_local = self._classifier._local if self._classifier else None
            if current_local and current_local.is_ready:
                old_metrics = evaluate_pipeline(current_local._pipeline, test_msgs, test_labels)

            self._log(f"[eval] 새 모델: {new_metrics}")
            if old_metrics:
                self._log(f"[eval] 현재 모델: {old_metrics}")

            if not is_new_better(new_metrics, old_metrics):
                self._log("[eval] 새 모델이 더 나쁨 → 기존 모델 유지 (롤백)")
                return

        # ── 배포 ──
        new_local.save(self.config.model_dir)
        new_clf = self._build_classifier()  # 새로 저장된 모델 로드
        self._classifier = new_clf
        self._log(f"[train] 모델 배포 (NG={selection.selected_pos} OK={selection.selected_neg})")

        if self.config.collect_only:
            self.config.collect_only = False
            self._log("[mode] 수집 → 자체 판단 모드로 전환")

    async def run(self) -> None:
        init_moderation_db(self.config.db_path)
        self._classifier = self._build_classifier()

        rules_text, _ = get_streamer_rules(self.config.db_path, self.config.streamer_id)
        if rules_text:
            self._log(f"[rules] 규칙 로드됨: {rules_text[:60]}...")
        else:
            self._log("[rules] 규칙 없음 — 먼저 규칙을 입력하세요")

        if self._classifier.is_local_ready:
            self._log("[classifier] 기존 로컬 모델 로드됨")
        else:
            self._log("[classifier] 로컬 모델 없음 → Claude API 사용 중")

        reconnect_delay = 3.0
        loop = asyncio.get_running_loop()

        while not self._stop_requested():
            try:
                self._log("채팅 웹소켓 연결 중...")
                async for event in websocket_events_with_moderation(
                    self.config.ws_url,
                    chat_no=self.config.chat_no,
                    ftk=self.config.ftk,
                    stop_requested=self._stop_requested,
                ):
                    now = loop.time()
                    if isinstance(event, ModerationEvent):
                        self._handle_moderation(event, now)
                    else:
                        self._handle_chat(event, now)

                    self._collect_fp_feedback(now)
                    self._maybe_retrain()

                    if self._stop_requested():
                        break

                if self._stop_requested():
                    break
                self._log(f"[warn] 연결 끊김, {reconnect_delay:.0f}초 후 재연결")
            except Exception as exc:
                self._log(f"[warn] 오류: {exc}, {reconnect_delay:.0f}초 후 재연결")

            if self._stop_requested():
                break
            await asyncio.sleep(reconnect_delay)

        self._log("모더레이션 파이프라인 종료")


def resolve_config(config: ModerationConfig) -> ModerationConfig:
    if config.broadcast_url and not config.ws_url:
        endpoints = resolve_soop_live_endpoints(config.broadcast_url)
        config.ws_url = endpoints.ws_url
        config.chat_no = endpoints.chat_no
        config.ftk = endpoints.ftk
        if not config.streamer_id:
            config.streamer_id = endpoints.bj_id
    if not config.ws_url:
        raise ValueError("broadcast_url 또는 ws_url 중 하나는 필수입니다")
    if not config.streamer_id:
        raise ValueError("streamer_id가 필요합니다")
    return config


def run_moderation_pipeline(config: ModerationConfig) -> None:
    config = resolve_config(config)
    asyncio.run(ModerationPipeline(config).run())
