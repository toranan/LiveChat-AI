from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(slots=True)
class ChatEvent:
    timestamp: float
    message: str
    user_id: str | None = None


@dataclass(slots=True)
class ModerationEvent:
    timestamp: float
    action: str  # "kick" | "mute"
    target_user_id: str
    target_nickname: str | None = None
    duration_sec: int = 0  # 0 = permanent (mute only)


@dataclass(slots=True)
class HighlightEvent:
    detected_at: datetime
    event_ts: float
    score: float
    window_sec: int
    threshold: float
