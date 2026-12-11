from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import dotenv
from openai import AzureOpenAI

from .shell import run_cmd, run_cmd_output

dotenv.load_dotenv()


_FALLBACK_TITLES = [
    "이 장면 때문에\n분위기가 바뀌었어요",
    "결국 여기서\n이야기가 달라졌어요",
    "사람들이 바로 반응한\n진짜 이유",
]

_CONTENT_TITLE_TEMPLATES = [
    "{subject}",
    "{subject}\n{detail}",
    "{subject}의 진짜 이유",
    "{subject} 했더니\n{detail}",
    "{subject} 때문에\n{detail}",
    "{subject}를\n말할 수밖에 없었던 이유",
]

DEFAULT_SUBTITLE_STYLE = (
    "FontName=Pretendard-Black,FontSize=8,PrimaryColour=&H00FFFFFF,"
    "BorderStyle=3,BackColour=&HAA000000,Outline=0,Shadow=0,"
    "MarginV=86,Alignment=2"
)

_WHISPER_MODEL_CACHE: dict[str, object] = {}


@dataclass(slots=True)
class SubtitleCue:
    start_sec: float
    end_sec: float
    text: str

    def to_dict(self) -> dict[str, float | str]:
        return {
            "start_sec": round(self.start_sec, 3),
            "end_sec": round(self.end_sec, 3),
            "text": self.text,
        }


def has_title_generation_config() -> bool:
    api_key = os.environ.get("AZURE_OPENAI_API_KEY")
    endpoint = os.environ.get("AZURE_OPENAI_ENDPOINT")
    return bool(api_key and endpoint)


def _extract_script_from_srt(srt_path: str | Path) -> str:
    srt_path = Path(srt_path)
    if not srt_path.exists():
        return ""
    content = srt_path.read_text(encoding="utf-8")
    blocks = content.strip().split("\n\n")
    lines: list[str] = []
    for block in blocks:
        parts = block.split("\n")
        if len(parts) >= 3:
            lines.append(" ".join(parts[2:]))
    return "\n".join(lines).strip()


def _normalize_title_text(value: str) -> str:
    cleaned = value.strip()
    cleaned = cleaned.replace('"', "").replace("'", "")
    cleaned = re.sub(r"^\s*(title|제목)\s*[:：-]\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _compact_phrase(value: str, max_len: int = 14) -> str:
    cleaned = re.sub(r"\[[^\]]+\]", " ", value)
    cleaned = re.sub(r"\([^)]*\)", " ", cleaned)
    cleaned = re.sub(r"[^0-9A-Za-z가-힣\s]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return ""
    if len(cleaned) <= max_len:
        return cleaned
    words = cleaned.split()
    compact = ""
    for word in words:
        candidate = f"{compact} {word}".strip()
        if len(candidate) > max_len and compact:
            break
        compact = candidate
    if compact:
        return compact
    return cleaned[:max_len].strip()


def _clean_sentence(value: str) -> str:
    cleaned = value.replace("\\n", " ").replace("\n", " ").strip()
    cleaned = re.sub(r"\[[^\]]+\]", " ", cleaned)
    cleaned = re.sub(r"\([^)]*\)", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned.strip(" \"'")


def _sentence_score(value: str) -> float:
    score = 0.0
    if 8 <= len(value) <= 28:
        score += 8
    elif len(value) <= 36:
        score += 5
    keywords = ["싶어요", "했더니", "이유", "결국", "만족", "문제", "반전", "바뀐", "처음", "여자친구"]
    for keyword in keywords:
        if keyword in value:
            score += 4
    if re.search(r"[0-9]", value):
        score += 1
    return score


def _extract_sentence_candidates(script: str) -> list[str]:
    raw_parts = re.split(r"[.!?。]+|\n+", script)
    sentences: list[str] = []
    for part in raw_parts:
        cleaned = _clean_sentence(part)
        if 6 <= len(cleaned) <= 36:
            sentences.append(cleaned)
    return sorted(set(sentences), key=_sentence_score, reverse=True)


def _score_phrase(value: str) -> float:
    score = min(len(value), 28)
    boosted_keywords = [
        "결국", "갑자기", "진짜", "반전", "레전드", "논란", "충격", "처음", "마침내", "미쳤",
        "소름", "실화", "대박", "썩은", "중고", "몸매", "비밀",
    ]
    for keyword in boosted_keywords:
        if keyword in value:
            score += 5
    if re.search(r"\d", value):
        score += 2
    return score


def _heuristic_title_candidates(script: str, count: int = 3) -> list[str]:
    suggestions: list[str] = []
    sentences = _extract_sentence_candidates(script)
    for sentence in sentences:
        normalized = _normalize_title_text(sentence)
        if normalized and normalized not in suggestions:
            suggestions.append(normalized)
        if len(suggestions) >= count:
            return suggestions

    phrases: list[str] = []
    for sentence in sentences:
        compact = _compact_phrase(sentence, max_len=16)
        if 4 <= len(compact) <= 18:
            phrases.append(compact)
    phrases = sorted(set(phrases), key=_score_phrase, reverse=True)

    subject = phrases[0] if phrases else ""
    detail = phrases[1] if len(phrases) > 1 else subject
    for template in _CONTENT_TITLE_TEMPLATES:
        if not subject:
            break
        title = template.format(subject=subject, detail=detail or subject)
        normalized = _normalize_title_text(title)
        if normalized and normalized not in suggestions:
            suggestions.append(normalized)
        if len(suggestions) >= count:
            return suggestions

    for index, phrase in enumerate(phrases[1 : max(count * 2, 6)]):
        title = f"{phrase}\n{_FALLBACK_TITLES[index % len(_FALLBACK_TITLES)]}"
        normalized = _normalize_title_text(title)
        if normalized and normalized not in suggestions:
            suggestions.append(normalized)
        if len(suggestions) >= count:
            return suggestions

    for fallback in _FALLBACK_TITLES:
        normalized = _normalize_title_text(fallback)
        if normalized not in suggestions:
            suggestions.append(normalized)
        if len(suggestions) >= count:
            break
    return suggestions[:count]


def _parse_ai_title_candidates(raw: str, count: int) -> list[str]:
    text = raw.strip()
    if not text:
        return []
    candidates: list[str] = []
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict) and "titles" in parsed:
            for item in parsed["titles"]:
                if isinstance(item, str):
                    normalized = _normalize_title_text(item)
                    if normalized and normalized not in candidates:
                        candidates.append(normalized)
        elif isinstance(parsed, list):
            for item in parsed:
                if isinstance(item, str):
                    normalized = _normalize_title_text(item)
                    if normalized and normalized not in candidates:
                        candidates.append(normalized)
    except json.JSONDecodeError:
        try:
            # Fallback if it returned {"titles": [...]} but we missed the JSON check
            parsed = json.loads(text.replace("```json", "").replace("```", "").strip())
            if isinstance(parsed, dict) and "titles" in parsed:
                for item in parsed["titles"]:
                    normalized = _normalize_title_text(item)
                    if normalized and normalized not in candidates:
                        candidates.append(normalized)
                return candidates[:count]
        except:
            pass
            
        chunks = re.split(r"\n\s*(?:[-*•]|\d+[.)])\s*|\n{2,}|(?:^|[\r\n])---+(?:$|[\r\n])", text)
        for chunk in chunks:
            normalized = _normalize_title_text(chunk)
            if normalized and normalized not in candidates:
                candidates.append(normalized)
    return candidates[:count]


def generate_title_candidates_from_srt(srt_path: str | Path, count: int = 3) -> list[str]:
    srt_path = Path(srt_path)
    if not srt_path.exists():
        return []

    script = _extract_script_from_srt(srt_path)
    if not script:
        return []

    if has_title_generation_config():
        api_key = os.environ.get("AZURE_OPENAI_API_KEY")
        endpoint = os.environ.get("AZURE_OPENAI_ENDPOINT")
        deployment = os.environ.get("AZURE_OPENAI_DEPLOYMENT", "gpt-4o")
        api_version = os.environ.get("AZURE_OPENAI_API_VERSION", "2025-01-01-preview")
        try:
            client = AzureOpenAI(
                api_key=api_key,
                azure_endpoint=endpoint,
                api_version=api_version,
            )
            response = client.chat.completions.create(
                model=deployment,
                response_format={"type": "json_object"},
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "너는 복잡한 내용을 한 줄로 요약하는 통찰력 있는 한국어 에디터다. "
                            "영상 내용을 분석해서 핵심 사건을 군더더기 없이 요약한 팩트 기반 제목 3개를 만들어라. "
                            "궁금증 유발보다 상황 요약에 집중하고, 과장된 표현이나 없는 사실은 넣지 마라. "
                            "핵심 인물, 사건, 결과를 최대한 구체적으로 드러내되 제목은 짧고 자연스럽게 써라. "
                            "문장 종결은 다양하게 하고, '~하는 이유'만 반복하지 마라. "
                            "대괄호, 따옴표, 이모지, 해시태그 같은 장식은 쓰지 마라. "
                            "반드시 JSON 객체 하나만 반환하고, 키는 titles 하나만 사용해라. "
                            "형식 예시: {\"titles\": [\"지금 주식하면 위험한 진짜 이유\", \"네이버 오류로 15년 전 답변 털린 봉준\", \"월급 200으로 포르쉐 타면 벌어지는 일\"]}"
                        ),
                    },
                    {
                        "role": "user",
                        "content": (
                            "다음 클립 내용을 보고 팩트 기반 제목 3개를 만들어줘.\n"
                            "전략:\n"
                            "- 상황 요약 중심, 낚시성 표현 최소화\n"
                            "- 핵심 키워드는 앞쪽에 배치\n"
                            "- 전체 길이는 되도록 15자 내외로 짧게\n"
                            "- 각 제목은 서로 다른 종결과 문장 형태 사용\n"
                            "- 커뮤니티나 단톡방에서 링크 공유할 때 붙일 법한 자연스러운 말투\n"
                            "- 반드시 정확히 3개만 생성\n"
                            "- 반드시 유효한 JSON만 반환: {\"titles\": [\"title1\", \"title2\", \"title3\"]}\n"
                            f"클립 내용:\n{script}"
                        ),
                    },
                ],
                max_tokens=140,
                temperature=0.6,
            )
            raw = response.choices[0].message.content or ""
            parsed = _parse_ai_title_candidates(raw, count)
            if parsed:
                return parsed
        except Exception as exc:
            print(f"Failed to generate title candidates: {exc}")

    return _heuristic_title_candidates(script, count=count)


def _parse_srt_timestamp(value: str) -> float:
    match = re.fullmatch(r"(\d+):(\d+):(\d+),(\d+)", value.strip())
    if not match:
        raise ValueError(f"Invalid SRT timestamp: {value!r}")
    hours, minutes, seconds, milliseconds = (int(part) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds + (milliseconds / 1000)


def _format_srt_timestamp(value: float) -> str:
    total_ms = max(0, int(round(value * 1000)))
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, milliseconds = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{milliseconds:03d}"


def parse_srt_cues(srt_path: str | Path) -> list[SubtitleCue]:
    srt_path = Path(srt_path)
    if not srt_path.exists():
        return []

    content = srt_path.read_text(encoding="utf-8").strip()
    if not content:
        return []

    cues: list[SubtitleCue] = []
    for block in re.split(r"\n\s*\n", content):
        lines = [line.rstrip() for line in block.splitlines() if line.strip()]
        if len(lines) < 2:
            continue
        timestamp_line = lines[1] if "-->" in lines[1] else lines[0]
        if "-->" not in timestamp_line:
            continue
        start_text, end_text = (part.strip() for part in timestamp_line.split("-->", 1))
        text_lines = lines[2:] if timestamp_line == lines[1] else lines[1:]
        text = "\n".join(text_lines).strip()
        if not text:
            continue
        cues.append(
            SubtitleCue(
                start_sec=_parse_srt_timestamp(start_text),
                end_sec=_parse_srt_timestamp(end_text),
                text=text,
            )
        )
    return cues


def write_srt_cues(cues: list[SubtitleCue], output_srt: str | Path) -> Path:
    output_srt = Path(output_srt)
    output_srt.parent.mkdir(parents=True, exist_ok=True)

    ordered = sorted(cues, key=lambda cue: (cue.start_sec, cue.end_sec))
    blocks: list[str] = []
    for index, cue in enumerate(ordered, start=1):
        if cue.end_sec <= cue.start_sec:
            continue
        blocks.append(
            "\n".join(
                [
                    str(index),
                    f"{_format_srt_timestamp(cue.start_sec)} --> {_format_srt_timestamp(cue.end_sec)}",
                    cue.text.strip(),
                ]
            ).strip()
        )
    output_srt.write_text("\n\n".join(blocks).strip() + ("\n" if blocks else ""), encoding="utf-8")
    return output_srt


def slice_subtitle_cues(
    cues: list[SubtitleCue],
    *,
    start_sec: float,
    end_sec: float,
) -> list[SubtitleCue]:
    sliced: list[SubtitleCue] = []
    for cue in cues:
        clipped_start = max(cue.start_sec, start_sec)
        clipped_end = min(cue.end_sec, end_sec)
        if clipped_end <= clipped_start:
            continue
        sliced.append(
            SubtitleCue(
                start_sec=max(0.0, clipped_start - start_sec),
                end_sec=max(0.0, clipped_end - start_sec),
                text=cue.text.strip(),
            )
        )
    return sliced


def _join_word_tokens(items: list[dict[str, object]]) -> str:
    text = "".join(str(item.get("word", "")) for item in items)
    text = re.sub(r"\s+([,.!?;:])", r"\1", text)
    text = re.sub(r"\s+", " ", text)
    return text.replace(".", "").replace("。", "").strip()


def _compact_char_len(value: str) -> int:
    return len(re.sub(r"\s+", "", value))


def _looks_like_sentence_end(value: str) -> bool:
    stripped = value.strip()
    if re.search(r"[.!?。！？]$", stripped):
        return True
    return bool(
        re.search(
            r"(입니다|습니다|했어요|해요|돼요|됐어요|예요|이에요|네요|군요|죠|잖아요|거예요|거에요|거든요|더라고요|라고요|싶어요|였어요|였네요)$",
            stripped,
        )
    )


def _ends_with_weak_break(value: str) -> bool:
    stripped = value.strip()
    return bool(re.search(r"(은|는|이|가|을|를|에|에서|에게|의|와|과|도|만|랑|하고|로|으로|및|또는)$", stripped))


def _merge_choppy_cues(cues: list[SubtitleCue]) -> list[SubtitleCue]:
    merged: list[SubtitleCue] = []
    for cue in cues:
        text = cue.text.strip()
        if not text:
            continue
        if not merged:
            merged.append(cue)
            continue
        prev = merged[-1]
        duration = cue.end_sec - cue.start_sec
        if duration <= 0.45 or _compact_char_len(text) <= 3:
            prev.text = f"{prev.text.rstrip()} {text.lstrip()}".strip()
            prev.end_sec = cue.end_sec
            continue
        merged.append(cue)
    return merged


def _split_text_on_sentence_punctuation(text: str) -> list[str]:
    parts = [
        item.strip()
        for item in re.split(r"(?<=[.!?。！？])(?:\s+)?(?=\S)", text.strip())
        if item.strip()
    ]
    return parts or [text.strip()]


def _split_repeated_short_phrases(text: str) -> list[str]:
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


def _split_cues_on_sentence_punctuation(cues: list[SubtitleCue]) -> list[SubtitleCue]:
    split_cues: list[SubtitleCue] = []
    for cue in cues:
        parts = _split_repeated_short_phrases(cue.text)
        if len(parts) <= 1:
            split_cues.append(cue)
            continue
        duration = max(0.0, cue.end_sec - cue.start_sec)
        if duration <= 0:
            continue
        weights = [max(1, _compact_char_len(part)) for part in parts]
        total_weight = sum(weights) or len(parts)
        cursor = cue.start_sec
        for index, part in enumerate(parts):
            if index == len(parts) - 1:
                split_cues.append(SubtitleCue(start_sec=cursor, end_sec=cue.end_sec, text=part))
                break
            part_duration = duration * (weights[index] / total_weight)
            next_cursor = min(cue.end_sec, cursor + part_duration)
            split_cues.append(SubtitleCue(start_sec=cursor, end_sec=next_cursor, text=part))
            cursor = next_cursor
    return split_cues


def tighten_subtitle_cues(cues: list[SubtitleCue]) -> list[SubtitleCue]:
    ordered = sorted(cues, key=lambda cue: (cue.start_sec, cue.end_sec))
    tightened: list[SubtitleCue] = []
    for index, cue in enumerate(ordered):
        text = cue.text.strip()
        if not text or cue.end_sec <= cue.start_sec:
            continue
        next_start = ordered[index + 1].start_sec if index + 1 < len(ordered) else None
        if next_start is not None:
            end_sec = max(cue.start_sec + 0.18, next_start - 0.02)
        else:
            end_sec = max(cue.start_sec + 0.18, cue.end_sec)
        tightened.append(
            SubtitleCue(
                start_sec=round(cue.start_sec, 3),
                end_sec=round(end_sec, 3),
                text=text,
            )
        )
    return tightened


def _segment_result_to_cues(result: dict[str, object]) -> list[SubtitleCue]:
    cues: list[SubtitleCue] = []
    segments = result.get("segments", [])
    if not isinstance(segments, list):
        return cues

    words: list[dict[str, object]] = []
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        segment_words = segment.get("words", [])
        if isinstance(segment_words, list):
            for word in segment_words:
                if not isinstance(word, dict):
                    continue
                if word.get("start") is None or word.get("end") is None:
                    continue
                if not str(word.get("word", "")).strip():
                    continue
                words.append(word)

    if words:
        group: list[dict[str, object]] = []
        for index, word in enumerate(words):
            group.append(word)
            next_word = words[index + 1] if index + 1 < len(words) else None
            group_start = float(group[0]["start"])
            group_end = float(group[-1]["end"])
            duration = group_end - group_start
            gap_to_next = (
                float(next_word["start"]) - group_end
                if next_word and next_word.get("start") is not None
                else 0.0
            )
            current_text = _join_word_tokens(group)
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
                cues.append(
                    SubtitleCue(
                        start_sec=group_start,
                        end_sec=group_end,
                        text=current_text,
                    )
                )
                group = []

    if cues:
        return tighten_subtitle_cues(_split_cues_on_sentence_punctuation(_merge_choppy_cues(cues)))

    for segment in segments:
        if not isinstance(segment, dict):
            continue
        try:
            start_sec = float(segment.get("start", 0.0))
            end_sec = float(segment.get("end", 0.0))
        except (TypeError, ValueError):
            continue
        text = str(segment.get("text", "")).strip()
        if text and end_sec > start_sec:
            cues.append(SubtitleCue(start_sec=start_sec, end_sec=end_sec, text=text))
    return tighten_subtitle_cues(_split_cues_on_sentence_punctuation(_merge_choppy_cues(cues)))


_WHISPERX_VENV_PYTHON = Path(__file__).parent.parent / ".venv-whisperx" / "bin" / "python"


class SubtitleCancelled(RuntimeError):
    pass


def _emit_subtitle_log(log_fn: Callable[[str], None] | None, message: str) -> None:
    if log_fn is not None:
        log_fn(message)


def _normalize_transcription_mode(mode: str) -> str:
    normalized = mode.strip().lower()
    if normalized == "auto":
        return "whisperx"
    if normalized not in {"whisperx", "fast", "none"}:
        raise ValueError("transcription_mode must be one of: whisperx, fast, none, auto")
    return normalized


def _looks_like_cancellation(text: str) -> bool:
    lowered = text.lower()
    return (
        "keyboardinterrupt" in lowered
        or "cancellation requested" in lowered
        or "cancelled" in lowered
        or "canceled" in lowered
    )


def _generate_srt_with_whisperx_subprocess(
    input_video: Path,
    output_srt: Path,
    *,
    model: str,
    language: str,
    log_fn: Callable[[str], None] | None = None,
) -> Path:
    """Run WhisperX in its dedicated Python 3.13 venv as a subprocess.

    WhisperX is installed in .venv-whisperx (Python 3.13) because the main
    app runs on Python 3.14 where WhisperX is not yet supported.
    """
    import subprocess

    python_bin = _WHISPERX_VENV_PYTHON
    if not python_bin.exists():
        raise FileNotFoundError(f"WhisperX venv not found at {python_bin}")

    worker_module = "chat_cut.whisperx_worker"
    cmd = [
        str(python_bin),
        "-m", worker_module,
        "--input", str(input_video),
        "--output", str(output_srt),
        "--model", model,
        "--language", language,
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=str(Path(__file__).parent.parent),
        bufsize=1,
    )
    stderr_lines: list[str] = []
    assert proc.stderr is not None
    for raw_line in proc.stderr:
        line = raw_line.rstrip()
        if not line:
            continue
        stderr_lines.append(line)
        _emit_subtitle_log(log_fn, line)
        print(line)
    returncode = proc.wait()
    if returncode != 0:
        stderr_text = "\n".join(stderr_lines)
        if _looks_like_cancellation(stderr_text):
            raise SubtitleCancelled("WhisperX transcription cancelled")
        raise RuntimeError(
            f"WhisperX worker failed (exit {returncode}):\n{stderr_text}"
        )
    if not output_srt.exists():
        raise RuntimeError("WhisperX worker did not produce an SRT file")
    return output_srt


def _load_whisper_model(model: str):
    import whisper

    cached = _WHISPER_MODEL_CACHE.get(model)
    if cached is not None:
        return cached
    loaded = whisper.load_model(model)
    _WHISPER_MODEL_CACHE[model] = loaded
    return loaded


def _generate_srt_with_faster_whisper(
    input_video: Path,
    output_srt: Path,
    *,
    model: str,
    language: str,
) -> Path:
    """faster-whisper based transcription with precise word-level timestamps.
    
    faster-whisper is the same engine WhisperX uses internally (CTranslate2),
    and supports Python 3.14+.
    """
    from faster_whisper import WhisperModel

    compute_type = "int8"
    device = "cpu"

    loaded = WhisperModel(model, device=device, compute_type=compute_type)
    segments_iter, _ = loaded.transcribe(
        str(input_video),
        language=language,
        task="transcribe",
        vad_filter=True,           # skip silence chunks automatically
        word_timestamps=True,      # precise word-level timing
        condition_on_previous_text=False,
    )

    # Build a dict that matches what _segment_result_to_cues expects
    raw_segments = []
    for seg in segments_iter:
        words = [
            {"word": w.word, "start": w.start, "end": w.end}
            for w in (seg.words or [])
        ]
        raw_segments.append({
            "start": seg.start,
            "end": seg.end,
            "text": seg.text.strip(),
            "words": words,
        })

    cues = _segment_result_to_cues({"segments": raw_segments})
    if not cues:
        raise RuntimeError("faster-whisper did not return subtitle cues")
    return write_srt_cues(cues, output_srt)


def _load_whisper_model(model: str):
    import whisper

    cached = _WHISPER_MODEL_CACHE.get(model)
    if cached is not None:
        return cached
    loaded = whisper.load_model(model)
    _WHISPER_MODEL_CACHE[model] = loaded
    return loaded


def _generate_srt_with_whisper_python(
    input_video: Path,
    output_srt: Path,
    *,
    model: str,
    language: str,
    transcription_mode: str,
    log_fn: Callable[[str], None] | None = None,
) -> Path:
    mode = _normalize_transcription_mode(transcription_mode)

    # 1. Try WhisperX via dedicated Python 3.13 venv (best quality: forced alignment)
    if mode == "whisperx" and _WHISPERX_VENV_PYTHON.exists():
        try:
            _emit_subtitle_log(log_fn, f"subtitle backend=whisperx model={model} lang={language}")
            return _generate_srt_with_whisperx_subprocess(
                input_video, output_srt, model=model, language=language, log_fn=log_fn
            )
        except SubtitleCancelled:
            _emit_subtitle_log(log_fn, "subtitle backend=whisperx cancelled")
            raise
        except Exception as exc:
            _emit_subtitle_log(log_fn, f"subtitle backend=whisperx failed: {exc}")
            print(f"[subtitle] WhisperX subprocess failed ({exc}), falling back...")

    # 2. Try faster-whisper (good word timestamps, VAD, CPU optimized)
    try:
        import faster_whisper  # noqa: F401
        _emit_subtitle_log(log_fn, f"subtitle backend=faster-whisper model={model} lang={language}")
        return _generate_srt_with_faster_whisper(input_video, output_srt, model=model, language=language)
    except ImportError:
        pass

    # 3. Fallback: plain whisper
    import whisper

    _emit_subtitle_log(log_fn, f"subtitle backend=whisper-python model={model} lang={language}")
    loaded_model = _load_whisper_model(model)
    result = whisper.transcribe(
        loaded_model,
        str(input_video),
        language=language,
        task="transcribe",
        verbose=False,
        fp16=False,
        word_timestamps=True,
        condition_on_previous_text=False,
    )
    cues = _segment_result_to_cues(result)
    if not cues:
        raise RuntimeError("Whisper Python API did not return subtitle cues")
    return write_srt_cues(cues, output_srt)


def generate_srt_with_whisper(
    input_video: str | Path,
    output_srt: str | Path,
    model: str = "large-v3-turbo",
    language: str = "ko",
    whisper_cmd: str = "whisper",
    transcription_mode: str = "whisperx",
    log_fn: Callable[[str], None] | None = None,
) -> Path:
    input_video = Path(input_video)
    output_srt = Path(output_srt)
    output_srt.parent.mkdir(parents=True, exist_ok=True)
    mode = _normalize_transcription_mode(transcription_mode)

    python_error: Exception | None = None
    try:
        return _generate_srt_with_whisper_python(
            input_video,
            output_srt,
            model=model,
            language=language,
            transcription_mode=mode,
            log_fn=log_fn,
        )
    except SubtitleCancelled:
        raise
    except Exception as exc:
        python_error = exc

    with TemporaryDirectory(prefix="chatcut_whisper_") as tmp:
        tmp_dir = Path(tmp)
        if shutil.which(whisper_cmd) is None:
            raise RuntimeError(f"Whisper transcription unavailable: {python_error}")
        _emit_subtitle_log(log_fn, f"subtitle backend=whisper-cli cmd={whisper_cmd} model={model} lang={language}")
        run_cmd(
            [
                whisper_cmd,
                str(input_video),
                "--model",
                model,
                "--language",
                language,
                "--output_format",
                "srt",
                "--output_dir",
                str(tmp_dir),
                "--fp16",
                "False",
            ]
        )
        generated = tmp_dir / f"{input_video.stem}.srt"
        if not generated.exists():
            candidates = list(tmp_dir.glob("*.srt"))
            if not candidates:
                raise RuntimeError("Whisper did not generate any srt file")
            generated = candidates[0]

        shutil.move(str(generated), str(output_srt))

    return output_srt


def generate_title_from_srt(srt_path: str | Path) -> str | None:
    """Return the top title candidate derived from the subtitle script."""
    candidates = generate_title_candidates_from_srt(srt_path, count=1)
    return candidates[0] if candidates else None


def _escape_filter_value(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace(",", "\\,")
        .replace("[", "\\[")
        .replace("]", "\\]")
        .replace("'", "\\'")
    )


def _ffmpeg_has_filter(name: str) -> bool:
    try:
        output = run_cmd_output(["ffmpeg", "-filters"])
    except RuntimeError:
        return False
    lines = output.splitlines()
    needle = f" {name} "
    return any(needle in line for line in lines)


def can_burn_subtitles() -> bool:
    return _ffmpeg_has_filter("subtitles")


def burn_subtitles(
    input_video: str | Path,
    subtitle_srt: str | Path,
    output_video: str | Path,
    subtitle_style: str | None = None,
) -> Path:
    input_video = Path(input_video)
    subtitle_srt = Path(subtitle_srt)
    output_video = Path(output_video)
    output_video.parent.mkdir(parents=True, exist_ok=True)

    if subtitle_style is None:
        subtitle_style = DEFAULT_SUBTITLE_STYLE

    if not can_burn_subtitles():
        shutil.copy2(input_video, output_video)
        return output_video

    font_dir = Path(__file__).resolve().parent.parent
    subtitle_filter_parts = [
        f"filename={_escape_filter_value(str(subtitle_srt.resolve()))}",
    ]
    if font_dir.exists():
        subtitle_filter_parts.append(f"fontsdir={_escape_filter_value(str(font_dir))}")
    subtitle_filter_parts.append(f"force_style={_escape_filter_value(subtitle_style)}")
    filter_v = f"subtitles={':'.join(subtitle_filter_parts)}"
    try:
        run_cmd(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(input_video),
                "-vf",
                filter_v,
                "-map",
                "0:v",
                "-map",
                "0:a?",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "21",
                "-c:a",
                "aac",
                "-b:a",
                "160k",
                str(output_video),
            ]
        )
    except RuntimeError as exc:
        error_text = str(exc)
        if "No such filter: 'subtitles'" in error_text or "Error parsing filterchain" in error_text:
            shutil.copy2(input_video, output_video)
            return output_video
        raise
    return output_video
