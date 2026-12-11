from __future__ import annotations

import os
import tempfile
from pathlib import Path

from .shell import run_cmd

# ──────────────────────────────────────────────────────────────────────────────
# Korean-capable font search order (macOS paths)
# ──────────────────────────────────────────────────────────────────────────────
_FONT_CANDIDATES = [
    os.path.join(os.path.dirname(__file__), "..", "Pretendard-Black.otf"),
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    "/System/Library/Fonts/Supplemental/AppleGothic.ttf",
    "/Library/Fonts/NanumGothic.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
]

def _hex_to_rgba(hex_color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    value = hex_color.strip().lstrip("#")
    if len(value) != 6:
        return (255, 255, 255, alpha)
    try:
        return (
            int(value[0:2], 16),
            int(value[2:4], 16),
            int(value[4:6], 16),
            alpha,
        )
    except ValueError:
        return (255, 255, 255, alpha)


def _pick_font(size: int = 80):
    """Return a Pillow ImageFont; fallback to default if no candidate exists."""
    try:
        from PIL import ImageFont
        for p in _FONT_CANDIDATES:
            if os.path.exists(p):
                try:
                    return ImageFont.truetype(p, size)
                except Exception:
                    continue
        return ImageFont.load_default()
    except ImportError:
        return None


def _make_title_png(
    title: str,
    width: int,
    height: int,
    *,
    panel_height: int = 360,
    font_size: int | None = None,
    text_align: str = "center",
    vertical_align: str = "top",
    box_x: int | None = None,
    box_y: int | None = None,
    box_width: int | None = None,
    box_height: int | None = None,
    primary_color: str = "#FFFFFF",
    accent_color: str = "#FFCC33",
    background_color: str = "#000000",
    background_opacity: float = 0.0,
) -> str | None:
    """Render title text onto a transparent PNG; returns tmp file path or None."""
    try:
        from PIL import Image, ImageDraw

        img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        font_size = font_size or max(60, width // 15)
        font = _pick_font(font_size)

        # Split on newlines
        lines = [line.strip() for line in title.replace("\\n", "\n").split("\n") if line.strip()]
        if not lines:
            return None

        box_x = 80 if box_x is None else box_x
        box_width = width - 160 if box_width is None else box_width
        box_height = min(panel_height - 40, 240) if box_height is None else box_height
        box_y = max(20, (panel_height - box_height) // 2) if box_y is None else box_y
        box_x = max(0, min(width - 40, box_x))
        box_y = max(0, min(height - 40, box_y))
        box_width = max(120, min(width - box_x, box_width))
        box_height = max(80, min(height - box_y, box_height))

        line_height = int(font_size * 1.08)
        total_h = len(lines) * line_height
        top_padding = max(20, int(box_height * 0.12))
        if vertical_align == "center":
            y_start = box_y + max(10, (box_height - total_h) // 2)
        else:
            y_start = box_y + top_padding

        if background_opacity > 0:
            alpha = max(0, min(255, int(255 * background_opacity)))
            draw.rounded_rectangle(
                (
                    box_x,
                    box_y,
                    box_x + box_width,
                    box_y + box_height,
                ),
                radius=28,
                fill=_hex_to_rgba(background_color, alpha),
            )

        for i, line in enumerate(lines):
            # Use textbbox if available (Pillow >= 8.0)
            try:
                bbox = draw.textbbox((0, 0), line, font=font)
                tw = bbox[2] - bbox[0]
            except AttributeError:
                tw, _ = draw.textsize(line, font=font)  # type: ignore

            if text_align == "left":
                x = box_x + 28
            elif text_align == "right":
                x = max(box_x + 16, box_x + box_width - tw - 28)
            else:
                x = box_x + (box_width - tw) // 2
            y = y_start + i * line_height

            if i == 0:
                fill = _hex_to_rgba(primary_color)
            else:
                fill = _hex_to_rgba(accent_color)

            # Heavy broadcast-style outline.
            stroke_width = max(4, font_size // 16)
            for dx, dy in [(-5, 4), (5, 4), (0, 6)]:
                draw.text((x + dx, y + dy), line, font=font, fill=(0, 0, 0, 210))
            draw.text(
                (x, y),
                line,
                font=font,
                fill=fill,
                stroke_width=stroke_width,
                stroke_fill=(0, 0, 0, 255),
            )

        fd, path = tempfile.mkstemp(suffix="_title.png")
        os.close(fd)
        img.save(path, "PNG")
        return path
    except Exception as e:
        print(f"[render] title PNG generation failed: {e}")
        return None


def render_vertical(
    input_video: str | Path,
    output_video: str | Path,
    cam_video: str | Path | None = None,
    width: int = 1080,
    height: int = 1920,
    cam_ratio: float = 0.35,
    title: str | None = None,
    layout: str = "crop_fill",
    title_panel_height: int = 360,
    title_font_size: int | None = None,
    title_text_align: str = "center",
    title_vertical_align: str = "top",
    title_box_x: int | None = None,
    title_box_y: int | None = None,
    title_box_width: int | None = None,
    title_box_height: int | None = None,
    title_primary_color: str = "#FFFFFF",
    title_accent_color: str = "#FFCC33",
    title_background_color: str = "#000000",
    title_background_opacity: float = 0.0,
    crop_x_pct: float = 50.0,
    crop_y_pct: float = 50.0,
    zoom_scale: float = 1.08,
) -> Path:
    input_video = Path(input_video)
    output_video = Path(output_video)
    output_video.parent.mkdir(parents=True, exist_ok=True)

    title_png: str | None = None
    if title:
        title_png = _make_title_png(
            title,
            width,
            height,
            panel_height=title_panel_height,
            font_size=title_font_size,
            text_align=title_text_align,
            vertical_align=title_vertical_align,
            box_x=title_box_x,
            box_y=title_box_y,
            box_width=title_box_width,
            box_height=title_box_height,
            primary_color=title_primary_color,
            accent_color=title_accent_color,
            background_color=title_background_color,
            background_opacity=title_background_opacity,
        )

    if cam_video is None:
        if layout == "top_title_stack":
            base_filter = (
                f"color=c=black:s={width}x{height}[bg];"
                f"[0:v]scale={width}:{height}:force_original_aspect_ratio=decrease[main];"
                f"[bg][main]overlay=(W-w)/2:(H-h)/2:shortest=1[base]"
            )
            if title_png and os.path.exists(title_png):
                filter_complex = (
                    f"{base_filter};"
                    f"movie='{title_png}'[title];"
                    f"[base][title]overlay=0:0[v]"
                )
                cmd = [
                    "ffmpeg", "-y",
                    "-i", str(input_video),
                    "-filter_complex", filter_complex,
                    "-map", "[v]",
                    "-map", "0:a?",
                    "-c:v", "libx264",
                    "-preset", "veryfast",
                    "-crf", "21",
                    "-c:a", "aac",
                    "-b:a", "160k",
                    str(output_video),
                ]
            else:
                cmd = [
                    "ffmpeg", "-y",
                    "-i", str(input_video),
                    "-filter_complex", base_filter.replace("[base]", "[v]"),
                    "-map", "[v]",
                    "-map", "0:a?",
                    "-c:v", "libx264",
                    "-preset", "veryfast",
                    "-crf", "21",
                    "-c:a", "aac",
                    "-b:a", "160k",
                    str(output_video),
                ]
        else:
            zoom_scale = max(1.0, min(1.35, float(zoom_scale)))
            scale_crop = (
                f"color=c=black:s={width}x{height}[bg];"
                f"[0:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"scale=iw*{zoom_scale:.4f}:ih*{zoom_scale:.4f}[main];"
                f"[bg][main]overlay=(W-w)/2:(H-h)/2:shortest=1"
            )

            if title_png and os.path.exists(title_png):
                # Overlay the title PNG on top of the scaled video using ffmpeg
                filter_complex = (
                    f"{scale_crop}[base];"
                    f"movie='{title_png}'[title];"
                    f"[base][title]overlay=0:0[v]"
                )
                cmd = [
                    "ffmpeg", "-y",
                    "-i", str(input_video),
                    "-filter_complex", filter_complex,
                    "-map", "[v]",
                    "-map", "0:a?",
                    "-c:v", "libx264",
                    "-preset", "veryfast",
                    "-crf", "21",
                    "-c:a", "aac",
                    "-b:a", "160k",
                    str(output_video),
                ]
            else:
                cmd = [
                    "ffmpeg", "-y",
                    "-i", str(input_video),
                    "-filter_complex", f"{scale_crop}[v]",
                    "-map", "[v]",
                    "-map", "0:a?",
                    "-c:v", "libx264",
                    "-preset", "veryfast",
                    "-crf", "21",
                    "-c:a", "aac",
                    "-b:a", "160k",
                    str(output_video),
                ]

        try:
            run_cmd(cmd)
        finally:
            if title_png and os.path.exists(title_png):
                os.remove(title_png)

        return output_video

    # ── Cam (picture-in-picture) mode ─────────────────────────────────────────
    top_h = int(height * cam_ratio)
    bottom_h = height - top_h
    base_filter = (
        f"[1:v]scale={width}:{top_h}:force_original_aspect_ratio=increase,crop={width}:{top_h}[cam];"
        f"[0:v]scale={width}:{bottom_h}:force_original_aspect_ratio=increase,crop={width}:{bottom_h}[main];"
        "[cam][main]vstack=inputs=2[stacked]"
    )

    if title_png and os.path.exists(title_png):
        filter_complex = (
            f"{base_filter};"
            f"movie='{title_png}'[title];"
            "[stacked][title]overlay=0:0[v]"
        )
    else:
        filter_complex = base_filter + "[v]"
        # fix label if no title
        filter_complex = filter_complex.replace("[stacked]", "").replace("[v]", "[v]")
        # simpler
        filter_complex = (
            f"[1:v]scale={width}:{top_h}:force_original_aspect_ratio=increase,crop={width}:{top_h}[cam];"
            f"[0:v]scale={width}:{bottom_h}:force_original_aspect_ratio=increase,crop={width}:{bottom_h}[main];"
            "[cam][main]vstack=inputs=2[v]"
        )

    cmd = [
        "ffmpeg", "-y",
        "-i", str(input_video),
        "-i", str(cam_video),
        "-filter_complex", filter_complex,
        "-map", "[v]",
        "-map", "0:a?",
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "21",
        "-c:a", "aac",
        "-b:a", "160k",
        str(output_video),
    ]

    try:
        run_cmd(cmd)
    finally:
        if title_png and os.path.exists(title_png):
            os.remove(title_png)

    return output_video
