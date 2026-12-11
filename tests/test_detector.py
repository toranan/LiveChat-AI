from chat_cut.models import ChatEvent
from pathlib import Path

from chat_cut.chat_ingest import load_events_from_file
from chat_cut.detector import DetectorConfig, detect_highlights


def test_detect_highlights_from_sample() -> None:
    events = load_events_from_file(Path("samples/chat_events.ndjson"))
    config = DetectorConfig(window_sec=12, threshold=0.9, cooldown_sec=30)
    highlights = detect_highlights(events, config)

    assert len(highlights) >= 2
    ts_values = [h.event_ts for h in highlights]
    assert any(115 <= ts <= 130 for ts in ts_values)
    assert any(325 <= ts <= 340 for ts in ts_values)


def test_single_strong_reaction_message_does_not_trigger_immediately() -> None:
    events = [
        ChatEvent(timestamp=5.0, message="평범한 채팅"),
        ChatEvent(timestamp=9.0, message="개웃기네", user_id="u1"),
    ]
    config = DetectorConfig(window_sec=12, threshold=0.9, cooldown_sec=30)

    highlights = detect_highlights(events, config)

    assert highlights == []


def test_clustered_laughter_density_triggers_highlight() -> None:
    events = [
        ChatEvent(timestamp=10.0, message="ㅋㅋㅋㅋ", user_id="u1"),
        ChatEvent(timestamp=11.0, message="개웃기네", user_id="u2"),
        ChatEvent(timestamp=12.0, message="ㅋㅋㅋ", user_id="u3"),
        ChatEvent(timestamp=13.0, message="밀도 높고", user_id="u4"),
        ChatEvent(timestamp=14.0, message="ㅋㅋㅋㅋ", user_id="u5"),
    ]
    config = DetectorConfig(window_sec=12, threshold=0.9, cooldown_sec=30)

    highlights = detect_highlights(events, config)

    assert len(highlights) == 1
    assert highlights[0].event_ts == 14.0
