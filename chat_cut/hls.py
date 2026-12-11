from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

from .shell import run_cmd


_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36"
)
_SOOP_REFERERS = (
    "https://play.sooplive.com/",
    "https://play.sooplive.co.kr/",
)


@dataclass(slots=True)
class Segment:
    uri: str
    start: float
    duration: float

    @property
    def end(self) -> float:
        return self.start + self.duration


def _fetch_text(url: str | Path) -> str:
    if _is_local_uri(url):
        return _as_local_path(url).read_text(encoding="utf-8", errors="replace")
    with _open_url(url, timeout=20) as resp:
        charset = resp.headers.get_content_charset() or "utf-8"
        return resp.read().decode(charset, errors="replace")


def _choose_variant(master_text: str, master_url: str | Path) -> str | Path:
    best_bw = -1
    best_uri: str | None = None
    lines = [line.strip() for line in master_text.splitlines() if line.strip()]

    for i, line in enumerate(lines):
        if not line.startswith("#EXT-X-STREAM-INF"):
            continue
        if i + 1 >= len(lines):
            continue
        m = re.search(r"BANDWIDTH=(\d+)", line)
        bw = int(m.group(1)) if m else 0
        uri = lines[i + 1]
        if uri.startswith("#"):
            continue
        if bw > best_bw:
            best_bw = bw
            best_uri = _resolve_uri(master_url, uri)

    if not best_uri:
        raise RuntimeError("Failed to resolve variant playlist from master m3u8")
    return best_uri


def _parse_media_playlist(media_text: str, media_url: str | Path) -> list[Segment]:
    lines = [line.strip() for line in media_text.splitlines() if line.strip()]
    timeline = 0.0
    pending_duration: float | None = None
    segments: list[Segment] = []

    for line in lines:
        if line.startswith("#EXTINF:"):
            duration_text = line.split(":", 1)[1].split(",", 1)[0].strip()
            pending_duration = float(duration_text)
            continue
        if line.startswith("#"):
            continue

        # media segment URI line
        duration = pending_duration if pending_duration is not None else 0.0
        segments.append(Segment(uri=str(_resolve_uri(media_url, line)), start=timeline, duration=duration))
        timeline += duration
        pending_duration = None

    if not segments:
        raise RuntimeError("No media segments found in m3u8")
    return segments


def load_segments(m3u8_url: str | Path) -> list[Segment]:
    text = _fetch_text(m3u8_url)
    if "#EXT-X-STREAM-INF" in text and "#EXTINF:" not in text:
        media_url = _choose_variant(text, m3u8_url)
        text = _fetch_text(media_url)
        return _parse_media_playlist(text, media_url)
    return _parse_media_playlist(text, m3u8_url)


def select_time_range(segments: list[Segment], start_sec: float, end_sec: float) -> list[Segment]:
    if end_sec <= start_sec:
        raise ValueError("end_sec must be greater than start_sec")
    selected = [seg for seg in segments if seg.end > start_sec and seg.start < end_sec]
    if not selected:
        raise RuntimeError("No HLS segments overlap requested time range")
    return selected


def _download_segment(uri: str | Path, path: Path) -> None:
    if _is_local_uri(uri):
        shutil.copyfile(_as_local_path(uri), path)
        return
    with _open_url(uri, timeout=30) as resp:
        with path.open("wb") as fp:
            while True:
                chunk = resp.read(1024 * 128)
                if not chunk:
                    break
                if chunk:
                    fp.write(chunk)


def _is_soop_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host.endswith("sooplive.com") or host.endswith("sooplive.co.kr")


def _is_local_uri(url: str | Path) -> bool:
    if isinstance(url, Path):
        return True
    text = str(url)
    if text.startswith("file://"):
        return True
    parsed = urlparse(text)
    return parsed.scheme == "" and Path(text).exists()


def _as_local_path(url: str | Path) -> Path:
    if isinstance(url, Path):
        return url
    text = str(url)
    if text.startswith("file://"):
        return Path(text.removeprefix("file://"))
    return Path(text)


def _resolve_uri(base: str | Path, ref: str) -> str | Path:
    if _is_local_uri(base):
        return (_as_local_path(base).parent / ref).resolve()
    return urljoin(str(base), ref)


def _candidate_headers(url: str) -> list[dict[str, str]]:
    base = {
        "User-Agent": _BROWSER_USER_AGENT,
        "Accept": "*/*",
        "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }
    if not _is_soop_url(url):
        return [base]

    candidates: list[dict[str, str]] = []
    for referer in _SOOP_REFERERS:
        headers = dict(base)
        headers["Origin"] = referer.rstrip("/")
        headers["Referer"] = referer
        candidates.append(headers)
    return candidates


def _open_url(url: str | Path, timeout: int):
    last_error: Exception | None = None
    for headers in _candidate_headers(url):
        req = Request(url, headers=headers)
        try:
            return urlopen(req, timeout=timeout)
        except HTTPError as exc:
            last_error = exc
            if exc.code != 403:
                raise
    if last_error is not None:
        raise last_error
    raise RuntimeError(f"Failed to open URL: {url}")


def extract_hls_window(
    m3u8_url: str,
    start_sec: float,
    end_sec: float,
    output_path: str | Path,
) -> Path:
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    segments = load_segments(m3u8_url)
    chosen = select_time_range(segments, start_sec, end_sec)

    with TemporaryDirectory(prefix="chatcut_hls_") as tmp:
        tmp_dir = Path(tmp)
        concat_file = tmp_dir / "concat.txt"

        local_paths: list[Path] = []
        for idx, seg in enumerate(chosen):
            local = tmp_dir / f"seg_{idx:05d}.ts"
            _download_segment(seg.uri, local)
            local_paths.append(local)

        concat_file.write_text(
            "\n".join(f"file '{p.as_posix()}'" for p in local_paths), encoding="utf-8"
        )

        stitched = tmp_dir / "stitched.ts"
        run_cmd(
            [
                "ffmpeg",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_file),
                "-c",
                "copy",
                str(stitched),
            ]
        )

        offset = max(0.0, start_sec - chosen[0].start)
        duration = end_sec - start_sec

        try:
            run_cmd(
                [
                    "ffmpeg",
                    "-y",
                    "-ss",
                    f"{offset:.3f}",
                    "-i",
                    str(stitched),
                    "-t",
                    f"{duration:.3f}",
                    "-c",
                    "copy",
                    str(output_path),
                ]
            )
        except RuntimeError:
            # Re-encode fallback when stream-copy trim is not supported.
            run_cmd(
                [
                    "ffmpeg",
                    "-y",
                    "-ss",
                    f"{offset:.3f}",
                    "-i",
                    str(stitched),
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
