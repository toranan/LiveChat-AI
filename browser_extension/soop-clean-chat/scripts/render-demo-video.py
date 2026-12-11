#!/usr/bin/env python3
"""Render the deterministic CleanChat portfolio demo to a 1080p MP4."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "dist" / "demo.html"
OUTPUT = ROOT.parents[1] / "reports" / "portfolio_assets" / "clean_chat_demo_20260913.mp4"


def main() -> None:
    if not DEMO.exists():
        raise SystemExit(f"Build the extension first: missing {DEMO}")

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cleanchat-video-") as temp_dir:
        recording_dir = Path(temp_dir)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 1920, "height": 1080},
                record_video_dir=str(recording_dir),
                record_video_size={"width": 1920, "height": 1080},
            )
            page = context.new_page()
            page.goto(
                f"{DEMO.as_uri()}?autoplay=1&controls=0",
                wait_until="load",
            )
            page.locator('[data-summary][aria-hidden="false"]').wait_for(
                state="visible",
                timeout=25_000,
            )
            page.wait_for_timeout(2_400)
            video = page.video
            context.close()
            if video is None:
                raise RuntimeError("Playwright did not create a video recording.")
            recorded_webm = Path(video.path())
            browser.close()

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
                "18",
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
