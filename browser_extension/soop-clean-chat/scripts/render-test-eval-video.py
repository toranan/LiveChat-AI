#!/usr/bin/env python3
"""Record a real CleanChat held-out evaluation streamed to the web dashboard."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[3]
SERVER = ROOT / "scripts/serve_clean_chat_test_eval.py"
SERVER_PYTHON = ROOT / ".venv/bin/python"
OUTPUT = ROOT / "reports/portfolio_assets/clean_chat_actual_test_run_20260913.mp4"
PORT = 8777


def wait_for_server(url: str, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                if response.status == 200:
                    return
        except OSError:
            time.sleep(0.2)
    raise TimeoutError(f"Evaluation server did not start: {url}")


def main() -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cleanchat-actual-eval-") as temp_dir:
        temp = Path(temp_dir)
        server_log = (temp / "server.log").open("w", encoding="utf-8")
        server = subprocess.Popen(
            [str(SERVER_PYTHON), str(SERVER), "--port", str(PORT)],
            cwd=ROOT,
            stdout=server_log,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            wait_for_server(f"http://127.0.0.1:{PORT}/health")
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                context = browser.new_context(
                    viewport={"width": 1920, "height": 1080},
                    record_video_dir=str(temp),
                    record_video_size={"width": 1920, "height": 1080},
                )
                page = context.new_page()
                page.goto(
                    f"http://127.0.0.1:{PORT}/eval.html?autostart=1",
                    wait_until="load",
                )
                page.locator('body[data-eval-complete="true"]').wait_for(
                    state="attached",
                    timeout=180_000,
                )
                page.wait_for_timeout(4_500)
                video = page.video
                context.close()
                if video is None:
                    raise RuntimeError("Playwright did not create a video recording.")
                recorded_webm = Path(video.path())
                browser.close()
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)
            server_log.close()

        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg is None:
            raise RuntimeError("ffmpeg is required to create the MP4.")
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-i",
                str(recorded_webm),
                "-an",
                "-c:v",
                "libx264",
                "-preset",
                "slow",
                "-crf",
                "19",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(OUTPUT),
            ],
            check=True,
        )

    print(OUTPUT)


if __name__ == "__main__":
    main()
