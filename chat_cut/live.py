from __future__ import annotations

import asyncio
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .chat_ingest import websocket_events
from .detector import RollingHighlightScorer, analyze_message
from .hls import extract_hls_window, load_segments
from .models import ChatEvent
from .render import render_vertical
from .subtitle import burn_subtitles, generate_srt_with_whisper, generate_title_from_srt


_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36"
)


class LocalHLSRecorder:
    def __init__(self, source_url: str, output_dir: Path, log_fn: Callable[[str], None]) -> None:
        self.source_url = source_url
        self.output_dir = output_dir
        self.log_fn = log_fn
        self.playlist_path = output_dir / "buffer.m3u8"
        self.segment_pattern = output_dir / "buffer_%05d.ts"
        self._proc: subprocess.Popen[bytes] | None = None

    def start(self, *, buffer_duration_sec: float) -> None:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        list_size = max(24, int(buffer_duration_sec / 4.0) + 6)
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
            "-user_agent",
            _BROWSER_USER_AGENT,
            "-headers",
            "Origin: https://play.sooplive.com\r\nReferer: https://play.sooplive.com/\r\n",
            "-i",
            self.source_url,
            "-map",
            "0:v?",
            "-map",
            "0:a?",
            "-c",
            "copy",
            "-f",
            "hls",
            "-hls_time",
            "4",
            "-hls_list_size",
            str(list_size),
            "-hls_flags",
            "delete_segments+append_list+omit_endlist+independent_segments+program_date_time",
            "-hls_segment_filename",
            str(self.segment_pattern),
            str(self.playlist_path),
        ]
        self.log_fn(
            f"Starting local DVR buffer (target={buffer_duration_sec:.0f}s, playlist={self.playlist_path.name})"
        )
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def ensure_running(self, *, buffer_duration_sec: float) -> None:
        if self.is_running():
            return
        self.start(buffer_duration_sec=buffer_duration_sec)

    def stop(self) -> None:
        if self._proc is None:
            return
        if self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait(timeout=5)
        self._proc = None


@dataclass(slots=True)
class LivePipelineConfig:
    ws_url: str
    m3u8_url: str
    output_dir: Path
    chat_no: str = ""
    ftk: str = ""
    max_clips: int = 0
    run_seconds: int = 0
    window_sec: int = 12
    threshold: float = 0.9
    cooldown_sec: int = 30
    pre_sec: float = 20.0
    post_sec: float = 40.0
    force_trigger_pre_sec: float = 45.0
    force_trigger_post_sec: float = 15.0
    trigger_delay_sec: float = 60.0
    edge_margin_sec: float = 1.5
    poll_interval_sec: float = 1.0
    title: str | None = None
    with_subtitle: bool = False
    subtitle_style: str | None = None
    whisper_model: str = "large-v3-turbo"
    whisper_lang: str = "ko"
    whisper_cmd: str = "whisper"
    transcription_mode: str = "whisperx"
    force_trigger_keywords: tuple[str, ...] = ("개웃기네",)
    log_fn: Callable[[str], None] | None = None
    stop_requested: Callable[[], bool] | None = None
    on_output_ready: Callable[[Path], None] | None = None


class LivePipelineRunner:
    def __init__(self, config: LivePipelineConfig) -> None:
        self.config = config
        self.last_trigger_ts = -100_000.0
        self.triggered = 0
        self.started_ts = 0.0
        self.outputs: list[Path] = []
        self._clip_lock = asyncio.Lock()
        self._scorer = RollingHighlightScorer(config.window_sec)
        self._chat_count = 0
        self._recorder = LocalHLSRecorder(
            config.m3u8_url,
            config.output_dir / "dvr",
            self._log,
        )

    @staticmethod
    def _format_elapsed(seconds: float) -> str:
        total_sec = max(0, int(seconds))
        minutes, secs = divmod(total_sec, 60)
        hours, minutes = divmod(minutes, 60)
        if hours > 0:
            return f"{hours:02d}:{minutes:02d}:{secs:02d}"
        return f"{minutes:02d}:{secs:02d}"

    def _stop_requested(self) -> bool:
        callback = self.config.stop_requested
        return bool(callback and callback())

    def _runtime_limit_reached(self, now: float) -> bool:
        return self.config.run_seconds > 0 and (now - self.started_ts) >= self.config.run_seconds

    def _clip_limit_reached(self) -> bool:
        return self.config.max_clips > 0 and self.triggered >= self.config.max_clips

    def _register_output(self, path: Path) -> None:
        if path not in self.outputs:
            self.outputs.append(path)
        if self.config.on_output_ready:
            self.config.on_output_ready(path)

    def _match_force_trigger(self, message: str) -> str | None:
        lowered = message.lower()
        for keyword in self.config.force_trigger_keywords:
            token = keyword.strip()
            if token and token.lower() in lowered:
                return token
        return None

    def _log(self, message: str) -> None:
        if self.config.log_fn:
            self.config.log_fn(message)
        else:
            print(message)

    def _dvr_buffer_duration_sec(self) -> float:
        return max(
            self.config.pre_sec + self.config.post_sec,
            self.config.force_trigger_pre_sec + self.config.force_trigger_post_sec,
        ) + 30.0

    async def _make_clip(
        self,
        clip_idx: int,
        *,
        trigger_target_sec: float,
        pre_sec: float,
        post_sec: float,
        trigger_reason: str,
    ) -> Path | None:
        async with self._clip_lock:
            duration = pre_sec + post_sec
            if duration <= 0:
                self._log(f"[clip {clip_idx}] invalid duration")
                return None
            clip_start_sec = max(0.0, trigger_target_sec - pre_sec)
            clip_end_sec = trigger_target_sec + post_sec
            self._log(
                f"[clip {clip_idx}] waiting for DVR buffer "
                f"({trigger_reason}, start={clip_start_sec:.1f}s end={clip_end_sec:.1f}s)"
            )
            loop = asyncio.get_running_loop()
            max_wait_sec = max(
                120.0,
                self.config.trigger_delay_sec + post_sec + 30.0,
                pre_sec + post_sec + 30.0,
            )
            deadline = loop.time() + max_wait_sec

            raw_dir = self.config.output_dir / "raw"
            vertical_dir = self.config.output_dir / "vertical"
            srt_dir = self.config.output_dir / "srt"
            final_dir = self.config.output_dir / "final"
            raw_dir.mkdir(parents=True, exist_ok=True)
            vertical_dir.mkdir(parents=True, exist_ok=True)
            srt_dir.mkdir(parents=True, exist_ok=True)
            final_dir.mkdir(parents=True, exist_ok=True)

            raw_path = raw_dir / f"live_clip_{clip_idx}.mp4"
            vertical_path = vertical_dir / f"live_clip_{clip_idx}.mp4"
            srt_path = srt_dir / f"live_clip_{clip_idx}.srt"
            final_path = final_dir / f"live_clip_{clip_idx}.mp4"

            attempt = 0
            while True:
                attempt += 1
                if loop.time() > deadline:
                    self._log(
                        f"[failed] live clip #{clip_idx} timed out waiting for DVR buffer "
                        f"after {max_wait_sec:.0f}s"
                    )
                    return None
                try:
                    self._recorder.ensure_running(buffer_duration_sec=self._dvr_buffer_duration_sec())
                    segments = await asyncio.to_thread(load_segments, self._recorder.playlist_path)
                except Exception as exc:
                    self._log(
                        f"[clip {clip_idx}] DVR playlist load failed "
                        f"(attempt {attempt}): {exc}"
                    )
                    await asyncio.sleep(self.config.poll_interval_sec)
                    continue

                dvr_start = segments[0].start
                dvr_end = max(dvr_start, segments[-1].end - self.config.edge_margin_sec)

                if dvr_end < clip_end_sec:
                    self._log(
                        f"[clip {clip_idx}] waiting for future buffer "
                        f"(attempt {attempt}, have_end={dvr_end:.1f}s "
                        f"need_end={clip_end_sec:.1f}s)"
                    )
                    await asyncio.sleep(self.config.poll_interval_sec)
                    continue

                if dvr_start > clip_start_sec:
                    self._log(
                        f"[clip {clip_idx}] DVR history window too short "
                        f"(attempt {attempt}, have_start={dvr_start:.1f}s "
                        f"need_start={clip_start_sec:.1f}s)"
                    )
                    await asyncio.sleep(self.config.poll_interval_sec)
                    continue

                try:
                    await asyncio.to_thread(
                        extract_hls_window,
                        self._recorder.playlist_path,
                        clip_start_sec,
                        clip_end_sec,
                        raw_path,
                    )

                    render_title = self.config.title
                    out_path = vertical_path

                    if self.config.with_subtitle:
                        await asyncio.to_thread(
                            generate_srt_with_whisper,
                            input_video=raw_path,
                            output_srt=srt_path,
                            model=self.config.whisper_model,
                            language=self.config.whisper_lang,
                            whisper_cmd=self.config.whisper_cmd,
                            transcription_mode=self.config.transcription_mode,
                            log_fn=lambda message: self._log(f"[clip {clip_idx}] {message}"),
                        )
                        if not render_title:
                            self._log(f"[clip {clip_idx}] Generating AI title from srt")
                            render_title = await asyncio.to_thread(
                                generate_title_from_srt,
                                srt_path,
                            )
                            if render_title:
                                self._log(f"[clip {clip_idx}] Generated Title: {render_title}")

                    await asyncio.to_thread(
                        render_vertical,
                        raw_path,
                        vertical_path,
                        title=render_title,
                    )

                    if self.config.with_subtitle:
                        await asyncio.to_thread(
                            burn_subtitles,
                            vertical_path,
                            srt_path,
                            final_path,
                            subtitle_style=self.config.subtitle_style,
                        )
                        out_path = final_path

                    self._register_output(out_path)
                    self._log(f"[done] live clip #{clip_idx} -> {out_path}")
                    return out_path
                except Exception as exc:
                    self._log(f"[clip {clip_idx}] render failed (attempt {attempt}): {exc}")
                    await asyncio.sleep(self.config.poll_interval_sec)

    async def run(self) -> list[Path]:
        self.config.output_dir.mkdir(parents=True, exist_ok=True)
        self._log("Live monitor started")
        tasks: list[asyncio.Task[Path | None]] = []
        loop = asyncio.get_running_loop()
        self._recorder.start(buffer_duration_sec=self._dvr_buffer_duration_sec())
        self.started_ts = loop.time()
        reconnect_delay_sec = 3.0
        reconnect_attempt = 0

        while True:
            now = loop.time()
            if self._stop_requested():
                self._log("Stop requested; stopping websocket collection")
                break
            if self._runtime_limit_reached(now):
                self._log("Live monitor window reached; stopping websocket collection")
                break
            if self._clip_limit_reached():
                self._log("Maximum clip count reached; stopping websocket collection")
                break

            reconnect_attempt += 1
            try:
                self._log(f"Connecting to live chat websocket (attempt {reconnect_attempt})")
                async for event in websocket_events(
                    self.config.ws_url,
                    chat_no=self.config.chat_no,
                    ftk=self.config.ftk,
                    stop_requested=self._stop_requested,
                ):
                    now = loop.time()
                    self._chat_count += 1
                    reconnect_attempt = 0
                    features = analyze_message(event.message)
                    if features.is_laughter:
                        preview = event.message.strip().replace("\n", " ")[:80]
                        actor = event.user_id or "anonymous"
                        self._log(f"[chat] reaction user={actor} message={preview}")
                    elif self._chat_count <= 5 or self._chat_count % 25 == 0:
                        preview = event.message.strip().replace("\n", " ")[:80]
                        self._log(f"[chat] received={self._chat_count} last={preview}")

                    signal = self._scorer.add(
                        ChatEvent(timestamp=now, message=event.message, user_id=event.user_id)
                    )
                    forced_keyword = self._match_force_trigger(event.message)

                    if (
                        (forced_keyword or signal.is_trigger(self.config.threshold))
                        and (now - self.last_trigger_ts) >= self.config.cooldown_sec
                        and not self._clip_limit_reached()
                    ):
                        self.triggered += 1
                        self.last_trigger_ts = now
                        clip_idx = self.triggered
                        monitor_elapsed = self._format_elapsed(now - self.started_ts)
                        trigger_target_sec = (now - self.started_ts) + self.config.trigger_delay_sec
                        if forced_keyword:
                            self._log(
                                f"[trigger] live clip #{clip_idx} forced='{forced_keyword}' "
                                f"rate={signal.current_rate:.2f}/s laugh_ratio={signal.laughter_ratio:.2f} "
                                f"monitor+{monitor_elapsed}"
                            )
                            clip_pre_sec = self.config.force_trigger_pre_sec
                            clip_post_sec = self.config.force_trigger_post_sec
                            trigger_reason = f"forced:{forced_keyword}"
                        else:
                            self._log(
                                f"[trigger] live clip #{clip_idx} signal={signal.score:.2f} "
                                f"rate={signal.current_rate:.2f}/s laugh_ratio={signal.laughter_ratio:.2f} "
                                f"monitor+{monitor_elapsed}"
                            )
                            clip_pre_sec = self.config.pre_sec
                            clip_post_sec = self.config.post_sec
                            trigger_reason = "density"
                        tasks.append(
                            asyncio.create_task(
                                self._make_clip(
                                    clip_idx,
                                    trigger_target_sec=trigger_target_sec,
                                    pre_sec=clip_pre_sec,
                                    post_sec=clip_post_sec,
                                    trigger_reason=trigger_reason,
                                )
                            )
                        )

                    if self._stop_requested():
                        self._log("Stop requested; stopping websocket collection")
                        break
                    if self._runtime_limit_reached(now):
                        self._log("Live monitor window reached; stopping websocket collection")
                        break
                    if self._clip_limit_reached():
                        self._log("Maximum clip count reached; stopping websocket collection")
                        break

                if self._stop_requested() or self._runtime_limit_reached(loop.time()) or self._clip_limit_reached():
                    break

                self._log(
                    f"[warn] websocket stream ended; retrying in {reconnect_delay_sec:.1f}s"
                )
            except Exception as exc:
                self._log(
                    f"[warn] websocket monitor disconnected: {exc} "
                    f"(retrying in {reconnect_delay_sec:.1f}s)"
                )

            if self._stop_requested():
                self._log("Stop requested; stopping websocket collection")
                break

            remaining = reconnect_delay_sec
            if self.config.run_seconds > 0:
                remaining = min(
                    reconnect_delay_sec,
                    self.config.run_seconds - (loop.time() - self.started_ts),
                )
            if remaining <= 0:
                self._log("Live monitor window reached; stopping websocket collection")
                break
            await asyncio.sleep(min(reconnect_delay_sec, remaining))

        if tasks:
            if self._stop_requested():
                self._log("Waiting for pending clip tasks to finish")
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for item in results:
                if isinstance(item, Exception):
                    self._log(f"[error] background clip task failed: {item}")
        else:
            self._log("No live trigger detected")

        if self._stop_requested():
            self._log(f"Live monitor stopped. generated={len(self.outputs)}")
        else:
            self._log(f"Live monitor finished. generated={len(self.outputs)}")
        self._recorder.stop()
        return self.outputs


def run_live_pipeline(config: LivePipelineConfig) -> list[Path]:
    runner = LivePipelineRunner(config)
    return asyncio.run(runner.run())
