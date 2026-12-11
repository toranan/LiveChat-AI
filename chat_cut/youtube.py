from __future__ import annotations

import json
import subprocess
from array import array
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

from .shell import run_cmd, run_cmd_output


USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/134.0.0.0 Safari/537.36"
)


@dataclass(slots=True)
class ReplayMarker:
    start_sec: float
    duration_sec: float
    score: float

    @property
    def peak_sec(self) -> float:
        return self.start_sec + (self.duration_sec / 2.0)


@dataclass(slots=True)
class ClipCandidate:
    start_sec: float
    end_sec: float
    peak_sec: float
    score: float
    source: str


def looks_like_youtube_url(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return host.endswith("youtube.com") or host.endswith("youtu.be")


def normalize_youtube_url(url: str) -> str:
    parsed = urlparse(url.strip())
    host = parsed.netloc.lower()
    if host.endswith("youtu.be"):
        video_id = parsed.path.strip("/").split("/", 1)[0]
        if not video_id:
            raise ValueError("Invalid youtu.be URL")
        return f"https://www.youtube.com/watch?v={video_id}"

    if not host.endswith("youtube.com"):
        raise ValueError("Only YouTube URLs are supported")

    if parsed.path == "/watch":
        video_id = parse_qs(parsed.query).get("v", [None])[0]
    elif parsed.path.startswith("/shorts/"):
        video_id = parsed.path.split("/", 2)[2]
    else:
        video_id = None
    if not video_id:
        raise ValueError("Failed to extract YouTube video id from URL")
    return f"https://www.youtube.com/watch?v={video_id}"


def fetch_youtube_html(url: str) -> str:
    req = Request(
        normalize_youtube_url(url),
        headers={
            "User-Agent": USER_AGENT,
            "Accept-Language": "en-US,en;q=0.9,ko;q=0.8",
        },
    )
    with urlopen(req, timeout=20) as resp:
        charset = resp.headers.get_content_charset() or "utf-8"
        return resp.read().decode(charset, errors="replace")


def extract_ytinitialdata(html: str) -> dict[str, object]:
    anchors = [
        "var ytInitialData = ",
        'window["ytInitialData"] = ',
        "window['ytInitialData'] = ",
        "ytInitialData = ",
    ]
    for anchor in anchors:
        idx = html.find(anchor)
        if idx < 0:
            continue
        start = html.find("{", idx)
        if start < 0:
            continue
        payload = _extract_balanced_json(html, start)
        return json.loads(payload)
    raise RuntimeError("ytInitialData not found in YouTube HTML")


def extract_most_replayed_markers(data: dict[str, object]) -> list[ReplayMarker]:
    candidates: list[list[ReplayMarker]] = []
    for node in _walk(data):
        if not isinstance(node, dict):
            continue
        heat_markers = node.get("heatMarkers")
        if not isinstance(heat_markers, list):
            continue
        parsed = _parse_heat_markers(heat_markers)
        if parsed:
            candidates.append(parsed)
    if not candidates:
        return []
    return max(candidates, key=len)


def select_replay_candidates(
    markers: list[ReplayMarker],
    *,
    duration_sec: float,
    clip_duration_sec: float,
    max_clips: int,
    min_gap_sec: float,
) -> list[ClipCandidate]:
    peaks = [(marker.peak_sec, marker.score) for marker in markers]
    return _select_peak_candidates(
        peaks,
        duration_sec=duration_sec,
        clip_duration_sec=clip_duration_sec,
        max_clips=max_clips,
        min_gap_sec=min_gap_sec,
        source="most_replayed",
    )


def detect_audio_peak_candidates(
    video_path: str | Path,
    *,
    clip_duration_sec: float,
    max_clips: int,
    min_gap_sec: float,
    bucket_sec: float = 5.0,
    sample_rate: int = 2000,
) -> list[ClipCandidate]:
    duration_sec = probe_media_duration(video_path)
    if duration_sec <= clip_duration_sec:
        return [
            ClipCandidate(
                start_sec=0.0,
                end_sec=duration_sec,
                peak_sec=duration_sec / 2.0,
                score=1.0,
                source="audio_peak",
            )
        ]

    pcm = _extract_pcm_mono(video_path, sample_rate=sample_rate)
    if not pcm:
        return [
            ClipCandidate(
                start_sec=max(0.0, (duration_sec - clip_duration_sec) / 2.0),
                end_sec=min(duration_sec, (duration_sec + clip_duration_sec) / 2.0),
                peak_sec=duration_sec / 2.0,
                score=0.1,
                source="audio_peak",
            )
        ]

    bucket_size = max(1, int(sample_rate * bucket_sec))
    energies: list[float] = []
    for idx in range(0, len(pcm), bucket_size):
        chunk = pcm[idx : idx + bucket_size]
        if not chunk:
            continue
        avg_abs = sum(abs(sample) for sample in chunk) / len(chunk)
        energies.append(avg_abs)

    if not energies:
        return []

    smoothed: list[float] = []
    for i, value in enumerate(energies):
        left = energies[i - 1] if i > 0 else value
        right = energies[i + 1] if i + 1 < len(energies) else value
        smoothed.append((left + value + right) / 3.0)

    max_energy = max(smoothed) or 1.0
    peaks = [
        ((i + 0.5) * bucket_sec, score / max_energy)
        for i, score in enumerate(smoothed)
    ]
    return _select_peak_candidates(
        peaks,
        duration_sec=duration_sec,
        clip_duration_sec=clip_duration_sec,
        max_clips=max_clips,
        min_gap_sec=min_gap_sec,
        source="audio_peak",
    )


def download_youtube_video(
    url: str,
    output_dir: str | Path,
    *,
    ytdlp_cmd: str = "yt-dlp",
    log_fn: Callable[[str], None] | None = None,
) -> Path:
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    template = output_dir / "source.%(ext)s"
    normalized_url = normalize_youtube_url(url)

    def emit(message: str) -> None:
        if log_fn is not None:
            log_fn(message)

    def run_ytdlp(cmd: list[str]) -> None:
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
        except FileNotFoundError as exc:
            raise RuntimeError(
                f"Required command not found: {cmd[0]}. Install it and ensure it is available on PATH."
            ) from exc

        assert proc.stdout is not None
        lines: list[str] = []
        for raw_line in proc.stdout:
            line = raw_line.rstrip()
            if not line:
                continue
            lines.append(line)
            emit(line)

        returncode = proc.wait()
        if returncode != 0:
            quoted = " ".join(subprocess.list2cmdline([part]) for part in cmd)
            combined_output = "\n".join(lines)
            raise RuntimeError(
                f"Command failed: {quoted}\nstdout:\n{combined_output}\nstderr:\n"
            )

    common_args = [
        ytdlp_cmd,
        "--no-playlist",
        "--restrict-filenames",
        "--newline",
        "--socket-timeout",
        "15",
        "--retries",
        "3",
        "--fragment-retries",
        "3",
        "--extractor-retries",
        "2",
        "-o",
        str(template),
        normalized_url,
    ]
    preferred_args = [
        ytdlp_cmd,
        "--no-playlist",
        "--restrict-filenames",
        "--newline",
        "--socket-timeout",
        "15",
        "--retries",
        "3",
        "--fragment-retries",
        "3",
        "--extractor-retries",
        "2",
        "-f",
        "mp4/best[ext=mp4]/best",
        "-o",
        str(template),
        normalized_url,
    ]

    try:
        emit("Starting YouTube download via yt-dlp (preferred mp4 format)")
        run_ytdlp(preferred_args)
    except RuntimeError:
        emit("Preferred mp4 format download failed; retrying with default format selection")
        run_ytdlp(common_args)

    candidates = sorted(output_dir.glob("source.*"))
    if not candidates:
        raise RuntimeError("yt-dlp completed but no downloaded source file was found")
    return candidates[0]


def extract_local_video_window(
    input_video: str | Path,
    start_sec: float,
    end_sec: float,
    output_path: str | Path,
) -> Path:
    input_video = Path(input_video)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    duration = max(0.1, end_sec - start_sec)
    try:
        run_cmd(
            [
                "ffmpeg",
                "-y",
                "-ss",
                f"{max(0.0, start_sec):.3f}",
                "-i",
                str(input_video),
                "-t",
                f"{duration:.3f}",
                "-c",
                "copy",
                str(output_path),
            ]
        )
    except RuntimeError:
        run_cmd(
            [
                "ffmpeg",
                "-y",
                "-ss",
                f"{max(0.0, start_sec):.3f}",
                "-i",
                str(input_video),
                "-t",
                f"{duration:.3f}",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "22",
                "-c:a",
                "aac",
                "-b:a",
                "160k",
                str(output_path),
            ]
        )
    return output_path


def probe_media_duration(input_video: str | Path) -> float:
    output = run_cmd_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(input_video),
        ]
    ).strip()
    try:
        return float(output)
    except ValueError as exc:
        raise RuntimeError(f"Failed to parse media duration: {output!r}") from exc


def _extract_balanced_json(text: str, start: int) -> str:
    depth = 0
    in_string = False
    escaped = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : idx + 1]
    raise RuntimeError("Failed to extract balanced JSON from YouTube HTML")


def _walk(node: object):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def _parse_heat_markers(items: list[object]) -> list[ReplayMarker]:
    markers: list[ReplayMarker] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        renderer = item.get("heatMarkerRenderer", item)
        if not isinstance(renderer, dict):
            continue
        start_ms = renderer.get("timeRangeStartMillis")
        duration_ms = renderer.get("markerDurationMillis")
        score = renderer.get("heatMarkerIntensityScoreNormalized")
        if start_ms is None or duration_ms is None or score is None:
            continue
        try:
            markers.append(
                ReplayMarker(
                    start_sec=float(start_ms) / 1000.0,
                    duration_sec=float(duration_ms) / 1000.0,
                    score=float(score),
                )
            )
        except (TypeError, ValueError):
            continue
    return markers


def _select_peak_candidates(
    peaks: list[tuple[float, float]],
    *,
    duration_sec: float,
    clip_duration_sec: float,
    max_clips: int,
    min_gap_sec: float,
    source: str,
) -> list[ClipCandidate]:
    if duration_sec <= 0:
        return []
    max_start = max(0.0, duration_sec - clip_duration_sec)
    selected: list[ClipCandidate] = []

    for peak_sec, score in sorted(peaks, key=lambda item: item[1], reverse=True):
        start_sec = max(0.0, min(max_start, peak_sec - (clip_duration_sec / 2.0)))
        end_sec = min(duration_sec, start_sec + clip_duration_sec)
        center_sec = start_sec + ((end_sec - start_sec) / 2.0)
        if any(abs(center_sec - item.peak_sec) < min_gap_sec for item in selected):
            continue
        selected.append(
            ClipCandidate(
                start_sec=start_sec,
                end_sec=end_sec,
                peak_sec=peak_sec,
                score=score,
                source=source,
            )
        )
        if len(selected) >= max_clips:
            break

    if selected:
        return selected

    center = duration_sec / 2.0
    start_sec = max(0.0, min(max_start, center - (clip_duration_sec / 2.0)))
    end_sec = min(duration_sec, start_sec + clip_duration_sec)
    return [
        ClipCandidate(
            start_sec=start_sec,
            end_sec=end_sec,
            peak_sec=center,
            score=0.01,
            source=source,
        )
    ]


def _extract_pcm_mono(input_video: str | Path, *, sample_rate: int) -> array:
    proc = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(input_video),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(sample_rate),
            "-f",
            "s16le",
            "-",
        ],
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        return array("h")
    samples = array("h")
    samples.frombytes(proc.stdout)
    if samples.itemsize != 2:
        raise RuntimeError("Expected 16-bit PCM samples")
    return samples
