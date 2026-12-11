from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone

from .models import ChatEvent, HighlightEvent


DEFAULT_LAUGHTER_KEYWORDS = (
    "ㅋㅋ",
    "ㅎㅎ",
    "개웃기네",
    "개웃김",
    "웃겼다",
    "웃김",
    "레전드",
    "미쳤다",
    "ㅁㅊ"
)

BASELINE_WINDOW_MULTIPLIER = 6
MIN_WINDOW_MESSAGES = 4
MIN_BASELINE_RATE = 0.12
MIN_LAUGHTER_RATIO = 0.65
MIN_BASELINE_LAUGHTER_RATIO = 0.08
RATE_SPIKE_MULTIPLIER = 1.2
LAUGHTER_RATIO_SPIKE_MULTIPLIER = 1.35
LAUGHTER_RATIO_SPIKE_DELTA = 0.08


@dataclass(slots=True)
class DetectorConfig:
    window_sec: int = 12
    threshold: float = 0.9
    cooldown_sec: int = 30


@dataclass(slots=True)
class MessageFeatures:
    is_laughter: bool


@dataclass(slots=True)
class HighlightSignal:
    score: float
    current_rate: float
    baseline_rate: float
    laughter_ratio: float
    baseline_laughter_ratio: float
    message_count: int

    def is_trigger(self, threshold: float) -> bool:
        if self.message_count < MIN_WINDOW_MESSAGES:
            return False
        if self.score < threshold:
            return False
        if self.current_rate < max(MIN_BASELINE_RATE, self.baseline_rate * RATE_SPIKE_MULTIPLIER):
            return False
        required_laughter_ratio = max(
            MIN_LAUGHTER_RATIO,
            self.baseline_laughter_ratio * LAUGHTER_RATIO_SPIKE_MULTIPLIER,
            self.baseline_laughter_ratio + LAUGHTER_RATIO_SPIKE_DELTA,
        )
        return self.laughter_ratio >= required_laughter_ratio


class RollingHighlightScorer:
    def __init__(self, window_sec: int, laughter_keywords: tuple[str, ...] | None = None) -> None:
        self.window_sec = max(window_sec, 1)
        self.baseline_window_sec = max(self.window_sec * BASELINE_WINDOW_MULTIPLIER, self.window_sec + 1)
        self.laughter_keywords = laughter_keywords or DEFAULT_LAUGHTER_KEYWORDS
        self.short_entries: deque[tuple[float, bool]] = deque()
        self.baseline_entries: deque[tuple[float, bool]] = deque()

    def add(self, event: ChatEvent) -> HighlightSignal:
        features = analyze_message(event.message, self.laughter_keywords)
        self.short_entries.append((event.timestamp, features.is_laughter))
        self.baseline_entries.append((event.timestamp, features.is_laughter))

        short_cutoff = event.timestamp - self.window_sec
        while self.short_entries and self.short_entries[0][0] < short_cutoff:
            self.short_entries.popleft()

        baseline_cutoff = event.timestamp - self.baseline_window_sec
        while self.baseline_entries and self.baseline_entries[0][0] < baseline_cutoff:
            self.baseline_entries.popleft()

        return compute_highlight_signal(
            self.short_entries,
            self.baseline_entries,
            self.window_sec,
            self.baseline_window_sec,
        )


def analyze_message(message: str, laughter_keywords: tuple[str, ...] | None = None) -> MessageFeatures:
    laughter_keywords = laughter_keywords or DEFAULT_LAUGHTER_KEYWORDS
    lowered = message.lower()
    is_laughter = any(keyword in lowered for keyword in laughter_keywords)
    if not is_laughter:
        laugh_count = message.count("ㅋ") + message.count("ㅎ")
        is_laughter = laugh_count >= 2
    return MessageFeatures(is_laughter=is_laughter)


def score_message(message: str, laughter_keywords: tuple[str, ...] | None = None) -> float:
    return 1.0 if analyze_message(message, laughter_keywords).is_laughter else 0.0


def compute_highlight_signal(
    short_entries: deque[tuple[float, bool]],
    baseline_entries: deque[tuple[float, bool]],
    window_sec: int,
    baseline_window_sec: int,
) -> HighlightSignal:
    message_count = len(short_entries)
    laughter_count = sum(1 for _, is_laughter in short_entries if is_laughter)
    baseline_message_count = max(0, len(baseline_entries) - message_count)
    baseline_laughter_count = max(
        0,
        sum(1 for _, is_laughter in baseline_entries if is_laughter) - laughter_count,
    )

    current_rate = message_count / max(window_sec, 1)
    prior_window_sec = max(baseline_window_sec - window_sec, 1)
    baseline_rate = baseline_message_count / prior_window_sec
    current_laughter_ratio = laughter_count / max(message_count, 1)
    baseline_laughter_ratio = baseline_laughter_count / max(baseline_message_count, 1)
    baseline_rate = max(baseline_rate, MIN_BASELINE_RATE)
    baseline_laughter_ratio = max(baseline_laughter_ratio, MIN_BASELINE_LAUGHTER_RATIO)

    score = current_rate * (0.5 + current_laughter_ratio * 2.0)
    return HighlightSignal(
        score=score,
        current_rate=current_rate,
        baseline_rate=baseline_rate,
        laughter_ratio=current_laughter_ratio,
        baseline_laughter_ratio=baseline_laughter_ratio,
        message_count=message_count,
    )


def detect_highlights(
    events: list[ChatEvent],
    config: DetectorConfig,
    laughter_keywords: tuple[str, ...] | None = None,
) -> list[HighlightEvent]:
    highlights: list[HighlightEvent] = []
    last_trigger_ts = -10_000.0
    scorer = RollingHighlightScorer(config.window_sec, laughter_keywords)

    for event in sorted(events, key=lambda e: e.timestamp):
        signal = scorer.add(event)
        if signal.is_trigger(config.threshold) and (event.timestamp - last_trigger_ts) >= config.cooldown_sec:
            highlights.append(
                HighlightEvent(
                    detected_at=datetime.now(timezone.utc),
                    event_ts=event.timestamp,
                    score=signal.score,
                    window_sec=config.window_sec,
                    threshold=config.threshold,
                )
            )
            last_trigger_ts = event.timestamp

    return highlights
