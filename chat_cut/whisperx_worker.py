"""
Standalone WhisperX worker script.

This script is intended to be run from the dedicated WhisperX Python 3.13 venv
because the main app runs on Python 3.14 where WhisperX is not installable.

Usage:
    /path/to/.venv-whisperx/bin/python -m chat_cut.whisperx_worker \
        --input /path/to/video.mp4 \
        --output /path/to/output.srt \
        --model small \
        --language ko
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _compact_char_len(value: str) -> int:
    import re
    return len(re.sub(r"\s+", "", value))


def _looks_like_sentence_end(value: str) -> bool:
    import re
    stripped = value.strip()
    if re.search(r"[.!?。！？]$", stripped):
        return True
    return bool(
        re.search(
            r"(입니다|습니다|했어요|해요|돼요|됐어요|예요|이에요|네요|군요|죠|잖아요|거예요|거에요|거든요|더라고요|라고요|싶어요|였어요|였네요|이야|거야|잖아|했어|했지|하지|이지|인데|ㄹ게|ㄹ게요|ㄴ거야|ㄴ거죠|거든|ㄱ게)$",
            stripped,
        )
    )


def _ends_with_weak_break(value: str) -> bool:
    import re
    stripped = value.strip()
    return bool(re.search(r"(은|는|이|가|을|를|에|에서|에게|의|와|과|도|만|랑|이랑|하고|로|으로|및|또는)$", stripped))


# WhisperX splits words on spaces for every language except these, so the
# words of all other languages (Korean included) must be re-joined with a space.
_LANGUAGES_WITHOUT_SPACES = {"ja", "zh"}


def _word_separator(language: str) -> str:
    return "" if language in _LANGUAGES_WITHOUT_SPACES else " "


def _join_word_tokens(words: list[dict], sep: str = " ") -> str:
    text = sep.join(str(w.get("word", "")).strip() for w in words)
    return text.replace(".", "").replace("。", "").strip()


def _split_text_on_sentence_punctuation(text: str) -> list[str]:
    import re

    parts = [
        item.strip()
        for item in re.split(r"(?<=[.!?。！？])(?:\s+)?(?=\S)", text.strip())
        if item.strip()
    ]
    return parts or [text.strip()]


def _split_repeated_short_phrases(text: str) -> list[str]:
    import re

    text = text.replace(".", "").replace("。", "").strip()
    parts = _split_text_on_sentence_punctuation(text)
    if len(parts) > 1:
        return parts

    repeated = [
        item.strip()
        for item in re.split(r"\s+", text.strip())
        if item.strip()
    ]
    if len(repeated) >= 3 and len(set(repeated)) == 1:
        token = repeated[0]
        if _compact_char_len(token) <= 6:
            return repeated

    matches = re.findall(r"[^\s.!?。！？]+[.!?。！？]?", text.strip())
    if len(matches) >= 3 and len(set(matches)) == 1 and _compact_char_len(matches[0]) <= 6:
        return [item.strip() for item in matches if item.strip()]

    tokens = [item.strip() for item in re.split(r"\s+", text.strip()) if item.strip()]
    if len(tokens) >= 2:
        interjections = {
            "아", "어", "오", "와", "우와", "어우", "헉", "헐", "오우", "아니", "아니요",
            "와우", "근데", "근데요",
        }
        chunks: list[str] = []
        current: list[str] = []
        for token in tokens:
            token_compact = _compact_char_len(token)
            current_text = " ".join(current).strip()
            current_compact = _compact_char_len(current_text)
            should_break = bool(
                current
                and (
                    token in interjections
                    or current_compact >= 8
                    or (current_compact >= 5 and token_compact >= 5)
                )
            )
            if should_break:
                chunks.append(current_text)
                current = [token]
            else:
                current.append(token)
        if current:
            chunks.append(" ".join(current).strip())
        compact_chunks = [chunk for chunk in chunks if chunk]
        if len(compact_chunks) > 1:
            return compact_chunks

    return parts


def _split_cues_on_sentence_punctuation(cues: list[dict]) -> list[dict]:
    split_cues: list[dict] = []
    for cue in cues:
        text = str(cue.get("text", "")).strip()
        parts = _split_repeated_short_phrases(text)
        if len(parts) <= 1:
            split_cues.append(cue)
            continue
        start_sec = float(cue["start_sec"])
        end_sec = float(cue["end_sec"])
        duration = max(0.0, end_sec - start_sec)
        if duration <= 0:
            continue
        weights = [max(1, _compact_char_len(part)) for part in parts]
        total_weight = sum(weights) or len(parts)
        cursor = start_sec
        for index, part in enumerate(parts):
            if index == len(parts) - 1:
                split_cues.append({"start_sec": round(cursor, 3), "end_sec": round(end_sec, 3), "text": part})
                break
            part_duration = duration * (weights[index] / total_weight)
            next_cursor = min(end_sec, cursor + part_duration)
            split_cues.append({"start_sec": round(cursor, 3), "end_sec": round(next_cursor, 3), "text": part})
            cursor = next_cursor
    return split_cues


def _tighten_cues(cues: list[dict]) -> list[dict]:
    ordered = sorted(cues, key=lambda cue: (float(cue["start_sec"]), float(cue["end_sec"])))
    tightened: list[dict] = []
    for idx, cue in enumerate(ordered):
        start_sec = float(cue["start_sec"])
        end_sec = float(cue["end_sec"])
        text = str(cue.get("text", "")).strip()
        if not text or end_sec <= start_sec:
            continue
        next_start = float(ordered[idx + 1]["start_sec"]) if idx + 1 < len(ordered) else None
        if next_start is not None:
            tightened_end = max(start_sec + 0.18, next_start - 0.02)
        else:
            tightened_end = max(start_sec + 0.18, end_sec)
        tightened.append({
            "start_sec": round(start_sec, 3),
            "end_sec": round(tightened_end, 3),
            "text": text,
        })
    return tightened


def _segment_to_cues(segments: list[dict], language: str = "ko") -> list[dict]:
    """Convert WhisperX aligned segments to subtitle cues."""
    cues: list[dict] = []
    sep = _word_separator(language)
    
    all_words: list[dict] = []
    for seg in segments:
        for w in seg.get("words", []):
            if w.get("start") is None or w.get("end") is None:
                continue
            if not str(w.get("word", "")).strip():
                continue
            all_words.append(w)
    
    if all_words:
        group: list[dict] = []
        for idx, word in enumerate(all_words):
            group.append(word)
            next_word = all_words[idx + 1] if idx + 1 < len(all_words) else None
            group_start = float(group[0]["start"])
            group_end = float(group[-1]["end"])
            duration = group_end - group_start
            gap_to_next = (
                float(next_word["start"]) - group_end
                if next_word and next_word.get("start") is not None
                else 0.0
            )
            current_text = _join_word_tokens(group, sep)
            compact_len = _compact_char_len(current_text)
            sentence_end = _looks_like_sentence_end(current_text)
            weak_break = _ends_with_weak_break(current_text)
            should_flush = (
                next_word is None
                or (sentence_end and compact_len >= 5)
                or (gap_to_next >= 0.25 and compact_len >= 7 and not weak_break)
                or (duration >= 2.2 and compact_len >= 8)
                or (compact_len >= 18 and not weak_break)
                or (len(group) >= 7 and compact_len >= 10)
            )
            if should_flush and current_text:
                cues.append({
                    "start_sec": round(group_start, 3),
                    "end_sec": round(group_end, 3),
                    "text": current_text,
                })
                group = []
        return _tighten_cues(_split_cues_on_sentence_punctuation(cues))

    # Fallback: use segment-level
    for seg in segments:
        start = seg.get("start", 0.0)
        end = seg.get("end", 0.0)
        text = str(seg.get("text", "")).strip()
        if text and end > start:
            cues.append({"start_sec": round(float(start), 3), "end_sec": round(float(end), 3), "text": text})
    return _tighten_cues(_split_cues_on_sentence_punctuation(cues))


def _format_srt_time(sec: float) -> str:
    total_ms = max(0, int(round(sec * 1000)))
    hours, r = divmod(total_ms, 3_600_000)
    minutes, r = divmod(r, 60_000)
    seconds, ms = divmod(r, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{ms:03d}"


def _write_srt(cues: list[dict], output_path: Path) -> None:
    lines = []
    for i, cue in enumerate(cues, start=1):
        lines.append(str(i))
        lines.append(f"{_format_srt_time(cue['start_sec'])} --> {_format_srt_time(cue['end_sec'])}")
        lines.append(cue["text"])
        lines.append("")
    output_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="WhisperX worker")
    parser.add_argument("--input", required=True, help="Path to input video/audio file")
    parser.add_argument("--output", required=True, help="Path to output SRT file")
    parser.add_argument("--model", default="large-v3-turbo", help="Whisper model size")
    parser.add_argument("--language", default="ko", help="Language code")
    args = parser.parse_args()

    input_path = Path(args.input)
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    import whisperx

    device = "cpu"
    compute_type = "int8"

    print(f"[whisperx_worker] Loading model={args.model} device={device}", file=sys.stderr)
    model = whisperx.load_model(args.model, device, compute_type=compute_type, language=args.language)
    audio = whisperx.load_audio(str(input_path))

    print("[whisperx_worker] Transcribing...", file=sys.stderr)
    result = model.transcribe(audio, batch_size=8, language=args.language)

    print("[whisperx_worker] Aligning word timestamps...", file=sys.stderr)
    try:
        align_model, metadata = whisperx.load_align_model(language_code=args.language, device=device)
        result = whisperx.align(
            result["segments"],
            align_model,
            metadata,
            audio,
            device,
            return_char_alignments=False,
        )
        segments = result.get("segments", []) if isinstance(result, dict) else result
    except Exception as exc:
        print(f"[whisperx_worker] Alignment failed ({exc}), using raw segments", file=sys.stderr)
        segments = result.get("segments", [])

    cues = _segment_to_cues(segments, args.language)
    if not cues:
        print("[whisperx_worker] ERROR: No cues generated", file=sys.stderr)
        sys.exit(1)

    _write_srt(cues, output_path)
    print(f"[whisperx_worker] Done. {len(cues)} cues → {output_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
