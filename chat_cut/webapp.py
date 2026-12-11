from __future__ import annotations

import argparse
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Lock
from uuid import uuid4

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from .chat_ingest import load_events_from_file
from .db import init_db, insert_chat_event, insert_highlight, list_highlights, update_highlight_status
from .detector import DetectorConfig, detect_highlights
from .hls import extract_hls_window
from .live import LivePipelineConfig, run_live_pipeline
from .models import ChatEvent
from .render import render_vertical
from .soop import looks_like_soop_broadcast_url, resolve_soop_live_endpoints
from .subtitle import (
    DEFAULT_SUBTITLE_STYLE,
    burn_subtitles,
    can_burn_subtitles,
    generate_srt_with_whisper,
    parse_srt_cues,
    generate_title_candidates_from_srt,
    generate_title_from_srt,
    has_title_generation_config,
    slice_subtitle_cues,
    SubtitleCue,
    tighten_subtitle_cues,
    write_srt_cues,
)
from .youtube import (
    detect_audio_peak_candidates,
    download_youtube_video,
    extract_local_video_window,
    extract_most_replayed_markers,
    extract_ytinitialdata,
    fetch_youtube_html,
    looks_like_youtube_url,
    probe_media_duration,
    select_replay_candidates,
)


ROOT_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT_DIR / "web"
RUNS_DIR = ROOT_DIR / "web_runs"
TEMPLATES_DIR = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"

RUNS_DIR.mkdir(parents=True, exist_ok=True)
MAX_JOB_LOG_LINES = 400


@dataclass(slots=True)
class FileJobConfig:
    job_id: str
    chat_file: Path
    m3u8_url: str
    title: str | None
    subtitle_style: str | None
    max_clips: int
    window: int
    threshold: float
    cooldown: int
    pre_sec: float
    post_sec: float
    whisper_model: str
    whisper_lang: str
    whisper_cmd: str
    transcription_mode: str


@dataclass(slots=True)
class LiveJobConfig:
    job_id: str
    ws_url: str
    m3u8_url: str
    output_dir: Path
    title: str | None
    subtitle_style: str | None
    max_clips: int
    run_seconds: int
    trigger_delay_sec: float
    window: int
    threshold: float
    cooldown: int
    pre_sec: float
    post_sec: float
    with_subtitle: bool
    whisper_model: str
    whisper_lang: str
    whisper_cmd: str
    transcription_mode: str
    chat_no: str = ""
    ftk: str = ""


@dataclass(slots=True)
class YouTubeJobConfig:
    job_id: str
    youtube_url: str
    output_dir: Path
    title: str | None
    subtitle_style: str | None
    max_clips: int
    clip_duration_sec: float
    candidate_gap_sec: float
    strategy: str
    with_subtitle: bool
    whisper_model: str
    whisper_lang: str
    whisper_cmd: str
    transcription_mode: str
    ytdlp_cmd: str


class RerenderRequest(BaseModel):
    artifact_id: str
    title: str | None = None
    layout: str = "top_title_stack"
    title_panel_height: int = 430
    title_font_size: int = 100
    title_text_align: str = "center"
    title_vertical_align: str = "center"
    title_box_x: int = 120
    title_box_y: int = 120
    title_box_width: int = 840
    title_box_height: int = 240
    title_primary_color: str = "#FFFFFF"
    title_accent_color: str = "#FFCC33"
    title_background_color: str = "#000000"
    title_background_opacity: float = 0.0
    crop_x_pct: float = 50.0
    crop_y_pct: float = 50.0
    zoom_scale: float = 1.08
    trim_start_sec: float = 0.0
    trim_end_sec: float = 45.0
    with_subtitle: bool = True
    subtitle_cues: list[dict[str, object]] = Field(default_factory=list)


@dataclass(slots=True)
class JobState:
    job_id: str
    mode: str = "file"
    status: str = "queued"
    message: str = ""
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    logs: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    artifacts: list[dict[str, object]] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "job_id": self.job_id,
            "mode": self.mode,
            "status": self.status,
            "message": self.message,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "logs": self.logs,
            "outputs": self.outputs,
            "artifacts": [
                {key: value for key, value in artifact.items() if not key.startswith("_")}
                for artifact in self.artifacts
            ],
        }


app = FastAPI(title="Chat-Cut Studio", version="0.1.0")
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
app.mount("/artifacts", StaticFiles(directory=str(RUNS_DIR)), name="artifacts")

_JOBS: dict[str, JobState] = {}
_JOBS_LOCK = Lock()
_LIVE_STOP_FLAGS: dict[str, Event] = {}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _append_log(job_id: str, message: str) -> None:
    with _JOBS_LOCK:
        job = _JOBS[job_id]
        job.logs.append(message)
        if len(job.logs) > MAX_JOB_LOG_LINES:
            job.logs = job.logs[-MAX_JOB_LOG_LINES:]
        job.updated_at = _utc_now()


def _set_job_state(
    job_id: str,
    *,
    status: str | None = None,
    message: str | None = None,
    outputs: list[str] | None = None,
    artifacts: list[dict[str, object]] | None = None,
) -> None:
    with _JOBS_LOCK:
        job = _JOBS[job_id]
        if status is not None:
            job.status = status
        if message is not None:
            job.message = message
        if outputs is not None:
            job.outputs = outputs
        if artifacts is not None:
            job.artifacts = artifacts
        job.updated_at = _utc_now()


def _create_job(job_id: str, mode: str) -> None:
    with _JOBS_LOCK:
        _JOBS[job_id] = JobState(job_id=job_id, mode=mode)


def _append_job_output(job_id: str, src: str) -> None:
    with _JOBS_LOCK:
        job = _JOBS[job_id]
        if src not in job.outputs:
            job.outputs.append(src)
        if job.status in {"running", "stopping"}:
            job.message = f"라이브 감시 중... 저장된 클립 {len(job.outputs)}개"
        job.updated_at = _utc_now()


def _cue_dicts(cues: list[SubtitleCue]) -> list[dict[str, float | str]]:
    return [cue.to_dict() for cue in cues]


def _coerce_subtitle_cues(items: object) -> list[SubtitleCue]:
    if not isinstance(items, list):
        return []

    cues: list[SubtitleCue] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            start_sec = float(item.get("start_sec", 0.0))
            end_sec = float(item.get("end_sec", 0.0))
        except (TypeError, ValueError):
            continue
        text = str(item.get("text", "")).strip()
        if not text or end_sec <= start_sec:
            continue
        cues.append(SubtitleCue(start_sec=start_sec, end_sec=end_sec, text=text))
    return sorted(cues, key=lambda cue: (cue.start_sec, cue.end_sec))


def _find_artifact(job_id: str, artifact_id: str) -> dict[str, object]:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            raise KeyError("job not found")
        for artifact in job.artifacts:
            if artifact.get("artifact_id") == artifact_id:
                return artifact
    raise KeyError("artifact not found")


def _replace_artifact(job_id: str, artifact_id: str, updated: dict[str, object]) -> None:
    with _JOBS_LOCK:
        job = _JOBS[job_id]
        new_artifacts: list[dict[str, object]] = []
        for artifact in job.artifacts:
            if artifact.get("artifact_id") == artifact_id:
                new_artifacts.append(updated)
            else:
                new_artifacts.append(artifact)
        job.artifacts = new_artifacts
        job.outputs = [str(item["src"]) for item in new_artifacts if item.get("src")]
        job.updated_at = _utc_now()


def _run_file_job(config: FileJobConfig) -> None:
    job_dir = RUNS_DIR / config.job_id
    output_dir = job_dir / "outputs"
    db_path = job_dir / "chatcut.db"

    try:
        _set_job_state(config.job_id, status="running", message="Loading chat events")
        init_db(db_path)

        events: list[ChatEvent] = load_events_from_file(config.chat_file)
        if not events:
            _set_job_state(config.job_id, status="failed", message="No chat events found")
            _append_log(config.job_id, "Input chat file is empty.")
            return

        _append_log(config.job_id, f"Loaded events: {len(events)}")
        for event in events:
            insert_chat_event(db_path, event)

        detector = DetectorConfig(
            window_sec=config.window,
            threshold=config.threshold,
            cooldown_sec=config.cooldown,
        )
        detected = detect_highlights(events, detector)
        for item in detected:
            insert_highlight(db_path, item)
        _append_log(config.job_id, f"Detected highlights: {len(detected)}")

        highlights = list_highlights(db_path, status="new", limit=config.max_clips)
        if not highlights:
            _set_job_state(config.job_id, status="done", message="No highlights detected")
            return

        raw_dir = output_dir / "raw"
        vertical_dir = output_dir / "vertical"
        srt_dir = output_dir / "srt"
        final_dir = output_dir / "final"
        artifact_links: list[str] = []

        for idx, row in enumerate(highlights, start=1):
            highlight_id = int(row["id"])
            event_ts = float(row["event_ts"])
            _set_job_state(
                config.job_id,
                message=f"Processing highlight {idx}/{len(highlights)} (ts={event_ts:.2f})",
            )

            raw_path = raw_dir / f"clip_{highlight_id}.mp4"
            vertical_path = vertical_dir / f"clip_{highlight_id}.mp4"
            srt_path = srt_dir / f"clip_{highlight_id}.srt"
            final_path = final_dir / f"clip_{highlight_id}.mp4"

            try:
                start = max(0.0, event_ts - config.pre_sec)
                end = event_ts + config.post_sec
                extract_hls_window(config.m3u8_url, start, end, raw_path)
                
                render_title = config.title
                if config.transcription_mode != "none":
                    generate_srt_with_whisper(
                        input_video=raw_path,
                        output_srt=srt_path,
                        model=config.whisper_model,
                        language=config.whisper_lang,
                        whisper_cmd=config.whisper_cmd,
                        transcription_mode=config.transcription_mode,
                        log_fn=lambda message: _append_log(config.job_id, f"[clip {idx}] {message}"),
                    )
                    if not render_title:
                        _set_job_state(config.job_id, message=f"Generating AI title for clip {idx}")
                        render_title = generate_title_from_srt(srt_path)
                        if render_title:
                            _append_log(config.job_id, f"Generated Title: {render_title}")
                else:
                    _append_log(config.job_id, f"[clip {idx}] transcript generation disabled (transcription_mode=none)")

                render_vertical(raw_path, vertical_path, title=render_title)
                out_path = vertical_path
                if srt_path.exists():
                    burn_subtitles(
                        vertical_path,
                        srt_path,
                        final_path,
                        subtitle_style=config.subtitle_style,
                    )
                    out_path = final_path
                update_highlight_status(db_path, highlight_id, "done")
                rel = out_path.relative_to(RUNS_DIR).as_posix()
                artifact_links.append(f"/artifacts/{rel}")
                _append_log(config.job_id, f"[done] highlight #{highlight_id}: {rel}")
            except Exception as exc:
                update_highlight_status(db_path, highlight_id, "failed")
                _append_log(config.job_id, f"[failed] highlight #{highlight_id}: {exc}")

        if artifact_links:
            _set_job_state(
                config.job_id,
                status="done",
                message=f"Completed {len(artifact_links)} clip(s)",
                outputs=artifact_links,
            )
        else:
            _set_job_state(
                config.job_id,
                status="failed",
                message="All highlights failed. Check logs.",
            )
    except Exception as exc:
        _append_log(config.job_id, traceback.format_exc())
        _set_job_state(config.job_id, status="failed", message=str(exc))


def _run_live_job(config: LiveJobConfig) -> None:
    stop_event = _LIVE_STOP_FLAGS.setdefault(config.job_id, Event())

    def _stop_requested() -> bool:
        return stop_event.is_set()

    def _on_output_ready(path: Path) -> None:
        rel = path.relative_to(RUNS_DIR).as_posix()
        _append_job_output(config.job_id, f"/artifacts/{rel}")

    try:
        _set_job_state(
            config.job_id,
            status="stopping" if _stop_requested() else "running",
            message=(
                "Stopping live monitor after current clip tasks finish"
                if _stop_requested()
                else "Live monitor started"
            ),
        )

        live_config = LivePipelineConfig(
            ws_url=config.ws_url,
            m3u8_url=config.m3u8_url,
            output_dir=config.output_dir,
            max_clips=config.max_clips,
            run_seconds=config.run_seconds,
            window_sec=config.window,
            threshold=config.threshold,
            cooldown_sec=config.cooldown,
            pre_sec=config.pre_sec,
            post_sec=config.post_sec,
            trigger_delay_sec=config.trigger_delay_sec,
            title=config.title,
            with_subtitle=config.with_subtitle,
            subtitle_style=config.subtitle_style,
            whisper_model=config.whisper_model,
            whisper_lang=config.whisper_lang,
            whisper_cmd=config.whisper_cmd,
            transcription_mode=config.transcription_mode,
            log_fn=lambda msg: _append_log(config.job_id, msg),
            chat_no=config.chat_no,
            ftk=config.ftk,
            stop_requested=_stop_requested,
            on_output_ready=_on_output_ready,
        )
        outputs = run_live_pipeline(live_config)
        links = [f"/artifacts/{path.relative_to(RUNS_DIR).as_posix()}" for path in outputs]

        if _stop_requested():
            _set_job_state(
                config.job_id,
                status="stopped",
                message=f"Live mode stopped. saved {len(links)} clip(s)",
                outputs=links,
            )
        elif links:
            _set_job_state(
                config.job_id,
                status="done",
                message=f"Live mode completed {len(links)} clip(s)",
                outputs=links,
            )
        else:
            _set_job_state(
                config.job_id,
                status="done",
                message="Live mode finished with no clips",
                outputs=[],
            )
    except Exception as exc:
        _append_log(config.job_id, traceback.format_exc())
        _set_job_state(config.job_id, status="failed", message=str(exc))
    finally:
        _LIVE_STOP_FLAGS.pop(config.job_id, None)


def _run_youtube_job(config: YouTubeJobConfig) -> None:
    try:
        _set_job_state(config.job_id, status="running", message="Resolving YouTube source")

        if not looks_like_youtube_url(config.youtube_url):
            raise RuntimeError("youtube_url must be a valid YouTube watch/shorts URL")

        job_root = RUNS_DIR / config.job_id
        input_dir = job_root / "input"
        raw_dir = config.output_dir / "raw"
        vertical_dir = config.output_dir / "vertical"
        srt_dir = config.output_dir / "srt"
        final_dir = config.output_dir / "final"

        markers = []
        if config.strategy in {"auto", "most_replayed"}:
            try:
                _append_log(config.job_id, "Fetching YouTube page HTML for Most Replayed markers")
                html = fetch_youtube_html(config.youtube_url)
                data = extract_ytinitialdata(html)
                markers = extract_most_replayed_markers(data)
                _append_log(config.job_id, f"Most Replayed markers found: {len(markers)}")
            except Exception as exc:
                _append_log(config.job_id, f"Most Replayed extraction unavailable: {exc}")

        _set_job_state(config.job_id, message="Downloading YouTube source video")
        _append_log(config.job_id, "Starting YouTube source download")
        source_video = download_youtube_video(
            config.youtube_url,
            input_dir,
            ytdlp_cmd=config.ytdlp_cmd,
            log_fn=lambda message: _append_log(config.job_id, f"[yt-dlp] {message}"),
        )
        duration_sec = probe_media_duration(source_video)
        _append_log(config.job_id, f"Source video ready: {source_video.name} ({duration_sec:.1f}s)")

        candidates = []
        if markers:
            candidates = select_replay_candidates(
                markers,
                duration_sec=duration_sec,
                clip_duration_sec=config.clip_duration_sec,
                max_clips=config.max_clips,
                min_gap_sec=config.candidate_gap_sec,
            )
            _append_log(config.job_id, f"Using Most Replayed candidates: {len(candidates)}")

        if not candidates:
            _append_log(config.job_id, "Falling back to audio peak detection")
            candidates = detect_audio_peak_candidates(
                source_video,
                clip_duration_sec=config.clip_duration_sec,
                max_clips=config.max_clips,
                min_gap_sec=config.candidate_gap_sec,
            )
            _append_log(config.job_id, f"Audio peak candidates: {len(candidates)}")

        if not candidates:
            raise RuntimeError("No YouTube clip candidates were generated")

        outputs: list[str] = []
        artifacts: list[dict[str, object]] = []
        context_padding_sec = 10.0
        for idx, candidate in enumerate(candidates, start=1):
            _append_log(
                config.job_id,
                (
                    f"[clip {idx}] candidate source={candidate.source} "
                    f"window={candidate.start_sec:.1f}-{candidate.end_sec:.1f}s "
                    f"peak={candidate.peak_sec:.1f}s score={candidate.score:.2f}"
                ),
            )
            _set_job_state(
                config.job_id,
                message=(
                    f"Rendering YouTube clip {idx}/{len(candidates)} "
                    f"({candidate.start_sec:.1f}s-{candidate.end_sec:.1f}s)"
                ),
            )
            raw_path = raw_dir / f"yt_clip_{idx}.mp4"
            vertical_path = vertical_dir / f"yt_clip_{idx}.mp4"
            srt_path = srt_dir / f"yt_clip_{idx}.srt"
            final_path = final_dir / f"yt_clip_{idx}.mp4"

            editor_start_sec = max(0.0, candidate.start_sec - context_padding_sec)
            editor_end_sec = min(duration_sec, candidate.end_sec + context_padding_sec)
            default_trim_start_sec = candidate.start_sec - editor_start_sec
            default_trim_end_sec = candidate.end_sec - editor_start_sec

            _append_log(
                config.job_id,
                (
                    f"[clip {idx}] extracting editor window -> {raw_path.name} "
                    f"({editor_start_sec:.1f}-{editor_end_sec:.1f}s)"
                ),
            )
            extract_local_video_window(
                source_video,
                editor_start_sec,
                editor_end_sec,
                raw_path,
            )
            _append_log(config.job_id, f"[clip {idx}] raw clip ready ({raw_path.name})")

            title_suggestions: list[str] = []
            subtitle_cues: list[SubtitleCue] = []
            
            render_title = config.title
            transcript_ready = False
            if config.transcription_mode == "none":
                _append_log(config.job_id, f"[clip {idx}] transcript generation disabled (transcription_mode=none)")
            else:
                try:
                    _append_log(
                        config.job_id,
                        (
                            f"[clip {idx}] transcript analysis start model={config.whisper_model} "
                            f"lang={config.whisper_lang} mode={config.transcription_mode} -> {srt_path.name}"
                        ),
                    )
                    generate_srt_with_whisper(
                        input_video=raw_path,
                        output_srt=srt_path,
                        model=config.whisper_model,
                        language=config.whisper_lang,
                        whisper_cmd=config.whisper_cmd,
                        transcription_mode=config.transcription_mode,
                        log_fn=lambda message: _append_log(config.job_id, f"[clip {idx}] {message}"),
                    )
                    transcript_ready = True
                    _append_log(config.job_id, f"[clip {idx}] transcript analysis done -> {srt_path.name}")
                    _set_job_state(config.job_id, message=f"Generating title suggestions for YouTube clip {idx}")
                    if has_title_generation_config():
                        _append_log(config.job_id, f"[clip {idx}] AI title suggestion generation start (Azure OpenAI)")
                    else:
                        _append_log(
                            config.job_id,
                            f"[clip {idx}] AI title suggestion unavailable; using local hook templates",
                        )
                    title_suggestions = generate_title_candidates_from_srt(srt_path, count=3)
                    subtitle_cues = parse_srt_cues(srt_path)
                    if title_suggestions:
                        _append_log(
                            config.job_id,
                            f"[clip {idx}] Title Suggestions: {' | '.join(title_suggestions)}",
                        )
                    else:
                        _append_log(config.job_id, f"[clip {idx}] title suggestion generation produced no candidates")
                except Exception as exc:
                    if config.with_subtitle:
                        raise
                    _append_log(
                        config.job_id,
                        f"[clip {idx}] transcript analysis unavailable; continuing without title suggestions ({exc})",
                    )

            raw_rel = raw_path.relative_to(RUNS_DIR).as_posix()
            raw_src = f"/artifacts/{raw_rel}"
            _append_log(config.job_id, f"[clip {idx}] draft clip ready for editor -> {raw_path.name}")
            outputs.append(raw_src)
            artifacts.append(
                {
                    "artifact_id": f"yt-{idx}",
                    "src": raw_src,
                    "preview_src": raw_src,
                    "editable": True,
                    "title": config.title or "",
                    "title_suggestions": title_suggestions,
                    "render_state": "draft",
                    "layout": "top_title_stack",
                    "title_panel_height": 430,
                    "title_font_size": 100,
                    "title_text_align": "center",
                    "title_vertical_align": "center",
                    "title_box_x": 120,
                    "title_box_y": 120,
                    "title_box_width": 840,
                    "title_box_height": 240,
                    "title_primary_color": "#FFFFFF",
                    "title_accent_color": "#FFCC33",
                    "title_background_color": "#000000",
                    "title_background_opacity": 0.0,
                    "zoom_scale": 1.08,
                    "with_subtitle": config.with_subtitle,
                    "has_subtitle": srt_path.exists(),
                    "subtitle_cues": _cue_dicts(subtitle_cues),
                    "subtitle_cues_relative_to_trim": False,
                    "trim_start_sec": round(default_trim_start_sec, 1),
                    "trim_end_sec": round(default_trim_end_sec, 1),
                    "editor_clip_duration_sec": round(editor_end_sec - editor_start_sec, 1),
                    "_raw_path": str(raw_path),
                    "_vertical_path": str(vertical_path),
                    "_final_path": str(final_path),
                    "_source_video_path": str(source_video),
                    "_editor_source_start_sec": editor_start_sec,
                    "_editor_source_end_sec": editor_end_sec,
                    "_srt_path": str(srt_path),
                    "_subtitle_style": config.subtitle_style,
                }
            )
            _append_log(
                config.job_id,
                (
                    f"[done] youtube clip #{idx}: source={candidate.source} "
                    f"peak={candidate.peak_sec:.1f}s score={candidate.score:.2f}"
                ),
            )

        _set_job_state(
            config.job_id,
            status="done",
            message=f"YouTube mode prepared {len(outputs)} editable clip(s)",
            outputs=outputs,
            artifacts=artifacts,
        )
    except Exception as exc:
        _append_log(config.job_id, traceback.format_exc())
        _set_job_state(config.job_id, status="failed", message=str(exc))


def _rerender_artifact_job(job_id: str, request: RerenderRequest) -> None:
    try:
        artifact = dict(_find_artifact(job_id, request.artifact_id))
        raw_path = Path(str(artifact["_raw_path"]))
        vertical_path = Path(str(artifact["_vertical_path"]))
        final_path = Path(str(artifact["_final_path"]))
        source_video_path = Path(str(artifact["_source_video_path"]))
        editor_source_start_sec = float(artifact.get("_editor_source_start_sec", 0.0))
        editor_source_end_sec = float(artifact.get("_editor_source_end_sec", 0.0))
        srt_value = artifact.get("_srt_path")
        srt_path = Path(str(srt_value)) if srt_value else None
        subtitle_style = str(artifact.get("_subtitle_style") or DEFAULT_SUBTITLE_STYLE)
        selected_raw_path = raw_path.parent / f"{raw_path.stem}_selected.mp4"
        selected_srt_path = raw_path.parent / f"{raw_path.stem}_selected.srt"

        _set_job_state(job_id, status="running", message=f"Re-rendering {request.artifact_id}")
        _append_log(
            job_id,
            (
                f"Re-render requested: artifact={request.artifact_id} "
                f"layout={request.layout} font={request.title_font_size}px "
                f"panel={request.title_panel_height}px align={request.title_text_align}/{request.title_vertical_align} "
                f"trim={request.trim_start_sec:.1f}-{request.trim_end_sec:.1f}s"
            ),
        )

        absolute_start_sec = editor_source_start_sec + request.trim_start_sec
        absolute_end_sec = editor_source_start_sec + request.trim_end_sec
        _append_log(job_id, f"[rerender {request.artifact_id}] extracting selected window")
        extract_local_video_window(
            source_video_path,
            absolute_start_sec,
            absolute_end_sec,
            selected_raw_path,
        )

        _append_log(job_id, f"[rerender {request.artifact_id}] vertical render start")
        render_vertical(
            selected_raw_path,
            vertical_path,
            title=(request.title or "").strip() or None,
            layout=request.layout,
            title_panel_height=request.title_panel_height,
            title_font_size=request.title_font_size,
            title_text_align=request.title_text_align,
            title_vertical_align=request.title_vertical_align,
            title_box_x=request.title_box_x,
            title_box_y=request.title_box_y,
            title_box_width=request.title_box_width,
            title_box_height=request.title_box_height,
            title_primary_color=request.title_primary_color,
            title_accent_color=request.title_accent_color,
            title_background_color=request.title_background_color,
            title_background_opacity=request.title_background_opacity,
            crop_x_pct=request.crop_x_pct,
            crop_y_pct=request.crop_y_pct,
            zoom_scale=request.zoom_scale,
        )
        _append_log(job_id, f"[rerender {request.artifact_id}] vertical render done")

        artifact_path = vertical_path
        if request.with_subtitle and srt_path and srt_path.exists():
            base_cues = _coerce_subtitle_cues(request.subtitle_cues) or _coerce_subtitle_cues(artifact.get("subtitle_cues"))
            if not base_cues:
                base_cues = parse_srt_cues(srt_path)
            trimmed_cues = slice_subtitle_cues(
                base_cues,
                start_sec=request.trim_start_sec,
                end_sec=request.trim_end_sec,
            )
            trimmed_cues = tighten_subtitle_cues(trimmed_cues)
            write_srt_cues(trimmed_cues, selected_srt_path)
            if not can_burn_subtitles():
                raise RuntimeError(
                    "Current ffmpeg build cannot burn subtitles. Install an ffmpeg build with libass/subtitles filter."
                )
            _append_log(job_id, f"[rerender {request.artifact_id}] subtitle burn start")
            burn_subtitles(
                vertical_path,
                selected_srt_path,
                final_path,
                subtitle_style=subtitle_style if subtitle_style else None,
            )
            artifact_path = final_path
            _append_log(job_id, f"[rerender {request.artifact_id}] final output ready")
        else:
            _append_log(job_id, f"[rerender {request.artifact_id}] subtitle step skipped")

        stored_cues = trimmed_cues if request.with_subtitle and srt_path and srt_path.exists() else (
            _coerce_subtitle_cues(request.subtitle_cues) or _coerce_subtitle_cues(artifact.get("subtitle_cues"))
        )
        if not stored_cues and srt_path and srt_path.exists():
            stored_cues = parse_srt_cues(srt_path)

        rel = artifact_path.relative_to(RUNS_DIR).as_posix()
        updated = {
            **artifact,
            "src": f"/artifacts/{rel}?v={int(datetime.now(timezone.utc).timestamp())}",
            "preview_src": artifact.get("preview_src", artifact.get("src")),
            "render_state": "rendered",
            "title": (request.title or "").strip(),
            "layout": request.layout,
            "title_panel_height": request.title_panel_height,
            "title_font_size": request.title_font_size,
            "title_text_align": request.title_text_align,
            "title_vertical_align": request.title_vertical_align,
            "title_box_x": request.title_box_x,
            "title_box_y": request.title_box_y,
            "title_box_width": request.title_box_width,
            "title_box_height": request.title_box_height,
            "title_primary_color": request.title_primary_color,
            "title_accent_color": request.title_accent_color,
            "title_background_color": request.title_background_color,
            "title_background_opacity": request.title_background_opacity,
            "crop_x_pct": request.crop_x_pct,
            "crop_y_pct": request.crop_y_pct,
            "zoom_scale": request.zoom_scale,
            "trim_start_sec": request.trim_start_sec,
            "trim_end_sec": request.trim_end_sec,
            "with_subtitle": request.with_subtitle and bool(srt_path and srt_path.exists()),
            "subtitle_cues": _cue_dicts(stored_cues),
            "subtitle_cues_relative_to_trim": bool(request.with_subtitle and srt_path and srt_path.exists()),
        }
        _replace_artifact(job_id, request.artifact_id, updated)
        _append_log(job_id, f"[done] re-rendered {request.artifact_id}")
        _set_job_state(job_id, status="done", message=f"Updated {request.artifact_id}")
    except Exception as exc:
        _append_log(job_id, traceback.format_exc())
        _set_job_state(job_id, status="failed", message=str(exc))


@app.get("/", response_class=HTMLResponse)
async def index(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "default_subtitle_style": DEFAULT_SUBTITLE_STYLE,
        },
    )


@app.post("/api/jobs")
async def create_job(
    background_tasks: BackgroundTasks,
    mode: str = Form("file"),
    chat_file: UploadFile | None = File(None),
    broadcast_url: str | None = Form(None),
    youtube_url: str | None = Form(None),
    youtube_strategy: str = Form("auto"),
    youtube_clip_duration_sec: float = Form(45.0),
    youtube_candidate_gap_sec: float = Form(30.0),
    ytdlp_cmd: str = Form("yt-dlp"),
    ws_url: str | None = Form(None),
    m3u8_url: str | None = Form(None),
    title: str | None = Form(None),
    subtitle_style: str | None = Form(None),
    max_clips: int = Form(3),
    run_seconds: int = Form(300),
    trigger_delay_sec: float = Form(60.0),
    window: int = Form(12),
    threshold: float = Form(0.9),
    cooldown: int = Form(30),
    pre_sec: float = Form(20.0),
    post_sec: float = Form(40.0),
    with_subtitle: bool = Form(False),
    whisper_model: str = Form("large-v3-turbo"),
    whisper_lang: str = Form("ko"),
    whisper_cmd: str = Form("whisper"),
    transcription_mode: str = Form("whisperx"),
) -> dict[str, object]:
    mode = mode.strip().lower()
    if mode not in {"file", "live", "youtube"}:
        raise HTTPException(status_code=400, detail="mode must be one of: file, live, youtube")

    job_id = uuid4().hex[:12]
    job_dir = RUNS_DIR / job_id / "input"
    job_dir.mkdir(parents=True, exist_ok=True)

    clean_title = title.strip() if title and title.strip() else None
    clean_style = subtitle_style.strip() if subtitle_style and subtitle_style.strip() else None
    clean_broadcast_url = broadcast_url.strip() if broadcast_url and broadcast_url.strip() else None
    clean_youtube_url = youtube_url.strip() if youtube_url and youtube_url.strip() else None
    clean_ws_url = ws_url.strip() if ws_url and ws_url.strip() else None
    clean_m3u8_url = m3u8_url.strip() if m3u8_url and m3u8_url.strip() else None
    clean_youtube_strategy = youtube_strategy.strip().lower()
    clean_ytdlp_cmd = ytdlp_cmd.strip()
    clean_transcription_mode = transcription_mode.strip().lower()
    if clean_transcription_mode not in {"whisperx", "fast", "none"}:
        raise HTTPException(status_code=400, detail="transcription_mode must be whisperx, fast, or none")
    effective_with_subtitle = with_subtitle and clean_transcription_mode != "none"

    if mode != "live":
        clean_broadcast_url = None
        clean_ws_url = None
    if mode != "youtube":
        clean_youtube_url = None
    if mode == "youtube":
        clean_m3u8_url = None
    if mode == "file":
        clean_broadcast_url = None
        clean_ws_url = None
        clean_youtube_url = None

    # Users often paste a SOOP page link into the m3u8 field by mistake.
    if mode == "live" and not clean_broadcast_url and clean_m3u8_url:
        if looks_like_soop_broadcast_url(clean_m3u8_url):
            clean_broadcast_url = clean_m3u8_url
            clean_m3u8_url = None

    resolved = None
    if clean_broadcast_url:
        try:
            resolved = resolve_soop_live_endpoints(clean_broadcast_url)
            clean_m3u8_url = resolved.m3u8_url
            if mode == "live":
                clean_ws_url = resolved.ws_url
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"broadcast_url resolution failed: {exc}") from exc

    if mode == "live":
        if not clean_broadcast_url and not clean_ws_url:
            raise HTTPException(status_code=400, detail="broadcast_url is required for live mode")
        if not clean_m3u8_url or not clean_m3u8_url.startswith("http"):
            raise HTTPException(status_code=400, detail="m3u8_url is required and must start with http/https")
        if not clean_ws_url:
            raise HTTPException(status_code=400, detail="broadcast_url resolution did not provide ws_url")

        _create_job(job_id, mode)
        _LIVE_STOP_FLAGS[job_id] = Event()
        _append_log(job_id, f"Job queued. mode={mode}")
        if resolved:
            _append_log(
                job_id,
                f"Resolved SOOP broadcast bj_id={resolved.bj_id} broad_no={resolved.broad_no}",
            )
            
        chat_no = resolved.chat_no if resolved else ""
        ftk = resolved.ftk if resolved else ""
        
        config = LiveJobConfig(
            job_id=job_id,
            ws_url=clean_ws_url,
            m3u8_url=clean_m3u8_url,
            output_dir=RUNS_DIR / job_id / "outputs",
            title=clean_title,
            subtitle_style=clean_style,
            max_clips=0,
            run_seconds=0,
            trigger_delay_sec=trigger_delay_sec,
            window=window,
            threshold=threshold,
            cooldown=cooldown,
            pre_sec=pre_sec,
            post_sec=post_sec,
            with_subtitle=effective_with_subtitle,
            whisper_model=whisper_model.strip(),
            whisper_lang=whisper_lang.strip(),
            whisper_cmd=whisper_cmd.strip(),
            transcription_mode=clean_transcription_mode,
            chat_no=chat_no,
            ftk=ftk,
        )
        background_tasks.add_task(_run_live_job, config)
        return {"job_id": job_id, "status": "queued", "mode": "live"}

    if mode == "youtube":
        if not clean_youtube_url:
            raise HTTPException(status_code=400, detail="youtube_url is required for youtube mode")
        if clean_youtube_strategy not in {"auto", "most_replayed", "audio_peak"}:
            raise HTTPException(status_code=400, detail="youtube_strategy must be auto, most_replayed, or audio_peak")
        if not clean_ytdlp_cmd:
            raise HTTPException(status_code=400, detail="ytdlp_cmd is required for youtube mode")

        _create_job(job_id, mode)
        _append_log(job_id, f"Job queued. mode={mode}")
        youtube_config = YouTubeJobConfig(
            job_id=job_id,
            youtube_url=clean_youtube_url,
            output_dir=RUNS_DIR / job_id / "outputs",
            title=clean_title,
            subtitle_style=clean_style,
            max_clips=max_clips,
            clip_duration_sec=youtube_clip_duration_sec,
            candidate_gap_sec=youtube_candidate_gap_sec,
            strategy=clean_youtube_strategy,
            with_subtitle=effective_with_subtitle,
            whisper_model=whisper_model.strip(),
            whisper_lang=whisper_lang.strip(),
            whisper_cmd=whisper_cmd.strip(),
            transcription_mode=clean_transcription_mode,
            ytdlp_cmd=clean_ytdlp_cmd,
        )
        background_tasks.add_task(_run_youtube_job, youtube_config)
        return {"job_id": job_id, "status": "queued", "mode": "youtube"}

    if chat_file is None:
        raise HTTPException(status_code=400, detail="chat_file is required for file mode")

    if not clean_m3u8_url or not clean_m3u8_url.startswith("http"):
        raise HTTPException(status_code=400, detail="m3u8_url is required and must start with http/https")

    payload = await chat_file.read()
    if not payload:
        raise HTTPException(status_code=400, detail="Uploaded chat file is empty")

    _create_job(job_id, mode)
    _append_log(job_id, f"Job queued. mode={mode}")
    if resolved:
        _append_log(
            job_id,
            f"Resolved SOOP broadcast bj_id={resolved.bj_id} broad_no={resolved.broad_no}",
        )
    chat_path = job_dir / (chat_file.filename or "chat_events.ndjson")
    chat_path.write_bytes(payload)
    file_config = FileJobConfig(
        job_id=job_id,
        chat_file=chat_path,
        m3u8_url=clean_m3u8_url,
        title=clean_title,
        subtitle_style=clean_style,
        max_clips=max_clips,
        window=window,
        threshold=threshold,
        cooldown=cooldown,
        pre_sec=pre_sec,
        post_sec=post_sec,
        whisper_model=whisper_model.strip(),
        whisper_lang=whisper_lang.strip(),
        whisper_cmd=whisper_cmd.strip(),
        transcription_mode=clean_transcription_mode,
    )
    background_tasks.add_task(_run_file_job, file_config)
    return {"job_id": job_id, "status": "queued", "mode": "file"}


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str) -> dict[str, object]:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return job.to_dict()


@app.post("/api/jobs/{job_id}/stop")
async def stop_job(job_id: str) -> dict[str, object]:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        if job.mode != "live":
            raise HTTPException(status_code=400, detail="Only live jobs can be stopped")
        if job.status in {"done", "failed", "stopped"}:
            return job.to_dict()

    stop_event = _LIVE_STOP_FLAGS.get(job_id)
    if stop_event is None:
        raise HTTPException(status_code=409, detail="Live stop controller is unavailable")
    stop_event.set()
    _append_log(job_id, "Stop requested by user")
    _set_job_state(
        job_id,
        status="stopping",
        message="Stopping live monitor after current clip tasks finish",
    )
    with _JOBS_LOCK:
        return _JOBS[job_id].to_dict()


@app.post("/api/jobs/{job_id}/rerender")
async def rerender_job_artifact(
    job_id: str,
    payload: RerenderRequest,
    background_tasks: BackgroundTasks,
) -> dict[str, object]:
    if payload.layout not in {"zoom_fill", "crop_fill", "top_title_stack"}:
        raise HTTPException(status_code=400, detail="layout must be zoom_fill, crop_fill, or top_title_stack")
    if payload.title_text_align not in {"left", "center", "right"}:
        raise HTTPException(status_code=400, detail="title_text_align must be left, center, or right")
    if payload.title_vertical_align not in {"top", "center"}:
        raise HTTPException(status_code=400, detail="title_vertical_align must be top or center")
    if payload.title_panel_height < 120 or payload.title_panel_height > 900:
        raise HTTPException(status_code=400, detail="title_panel_height must be between 120 and 900")
    if payload.title_font_size < 32 or payload.title_font_size > 220:
        raise HTTPException(status_code=400, detail="title_font_size must be between 32 and 220")
    if payload.title_box_x < 0 or payload.title_box_x > 1080:
        raise HTTPException(status_code=400, detail="title_box_x must be between 0 and 1080")
    if payload.title_box_y < 0 or payload.title_box_y > 1920:
        raise HTTPException(status_code=400, detail="title_box_y must be between 0 and 1920")
    if payload.title_box_width < 120 or payload.title_box_width > 1080:
        raise HTTPException(status_code=400, detail="title_box_width must be between 120 and 1080")
    if payload.title_box_height < 80 or payload.title_box_height > 900:
        raise HTTPException(status_code=400, detail="title_box_height must be between 80 and 900")
    if payload.title_background_opacity < 0.0 or payload.title_background_opacity > 1.0:
        raise HTTPException(status_code=400, detail="title_background_opacity must be between 0.0 and 1.0")
    if payload.zoom_scale < 1.0 or payload.zoom_scale > 1.35:
        raise HTTPException(status_code=400, detail="zoom_scale must be between 1.0 and 1.35")
    if payload.trim_start_sec < 0.0:
        raise HTTPException(status_code=400, detail="trim_start_sec must be >= 0")
    if payload.trim_end_sec <= payload.trim_start_sec:
        raise HTTPException(status_code=400, detail="trim_end_sec must be greater than trim_start_sec")

    try:
        artifact = _find_artifact(job_id, payload.artifact_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    editor_clip_duration_sec = float(artifact.get("editor_clip_duration_sec", 0.0))
    if editor_clip_duration_sec and payload.trim_end_sec > editor_clip_duration_sec:
        raise HTTPException(status_code=400, detail="trim_end_sec exceeds editor clip duration")
    if payload.trim_end_sec - payload.trim_start_sec < 10.0:
        raise HTTPException(status_code=400, detail="selected clip must be at least 10 seconds long")

    background_tasks.add_task(_rerender_artifact_job, job_id, payload)
    _append_log(job_id, f"Queued re-render for {payload.artifact_id}")
    _set_job_state(job_id, status="queued", message=f"Queued re-render for {payload.artifact_id}")
    return {"job_id": job_id, "status": "queued", "artifact_id": payload.artifact_id}


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Chat-Cut web server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()

    import uvicorn

    uvicorn.run("chat_cut.webapp:app", host=args.host, port=args.port, reload=args.reload)


if __name__ == "__main__":
    main()
