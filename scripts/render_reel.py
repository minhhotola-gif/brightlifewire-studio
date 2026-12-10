"""
render_reel.py — Composite 1080x1920 vertical 9:16 Reels MP4 using
3 B-roll clips, Kokoro-ONNX narration audio, 4 dynamic visual layouts,
and Pillow-rendered headline/caption overlays via MoviePy.
"""

from __future__ import annotations

import math
import textwrap
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

REEL_WIDTH = 1080
REEL_HEIGHT = 1920
REEL_FPS = 30
SUPPORTED_LAYOUTS = ("dark_navy", "tactical_dark", "grid_amber", "tech_cyber")

LAYOUT_STYLES: dict[str, dict[str, Any]] = {
    "dark_navy": {
        "bg": (11, 19, 43, 218),
        "accent": (56, 189, 248, 255),
        "pill_text": (11, 19, 43, 255),
        "headline": (248, 250, 252, 255),
        "caption_bg": (15, 23, 42, 210),
        "caption_text": (255, 255, 255, 255),
        "grid": False,
    },
    "tactical_dark": {
        "bg": (17, 24, 39, 224),
        "accent": (16, 185, 129, 255),
        "pill_text": (6, 24, 18, 255),
        "headline": (249, 250, 251, 255),
        "caption_bg": (17, 24, 39, 218),
        "caption_text": (243, 244, 246, 255),
        "grid": False,
    },
    "grid_amber": {
        "bg": (24, 18, 11, 224),
        "accent": (245, 158, 11, 255),
        "pill_text": (24, 18, 11, 255),
        "headline": (255, 251, 235, 255),
        "caption_bg": (28, 20, 12, 218),
        "caption_text": (254, 243, 199, 255),
        "grid": True,
    },
    "tech_cyber": {
        "bg": (9, 13, 31, 220),
        "accent": (34, 211, 238, 255),
        "pill_text": (9, 13, 31, 255),
        "headline": (240, 249, 255, 255),
        "caption_bg": (17, 20, 48, 215),
        "caption_text": (224, 242, 254, 255),
        "grid": True,
    },
}

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/segoeui.ttf",
]


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load a crisp bold sans-serif font across Linux CI and Windows."""
    for path in FONT_CANDIDATES:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _import_moviepy() -> tuple[Any, Any, Any, Any, Any]:
    """Support both MoviePy 1.x (moviepy.editor) and MoviePy 2.x (moviepy)."""
    try:
        from moviepy import (  # type: ignore
            AudioFileClip,
            CompositeVideoClip,
            ImageClip,
            VideoFileClip,
            concatenate_videoclips,
        )
    except ImportError:
        from moviepy.editor import (  # type: ignore
            AudioFileClip,
            CompositeVideoClip,
            ImageClip,
            VideoFileClip,
            concatenate_videoclips,
        )
    return VideoFileClip, AudioFileClip, ImageClip, CompositeVideoClip, concatenate_videoclips


def _with_duration(clip: Any, duration: float) -> Any:
    return clip.with_duration(duration) if hasattr(clip, "with_duration") else clip.set_duration(duration)


def _with_start(clip: Any, start: float) -> Any:
    return clip.with_start(start) if hasattr(clip, "with_start") else clip.set_start(start)


def _with_audio(clip: Any, audio: Any) -> Any:
    return clip.with_audio(audio) if hasattr(clip, "with_audio") else clip.set_audio(audio)


def _subclip(clip: Any, start: float, end: float) -> Any:
    return clip.subclipped(start, end) if hasattr(clip, "subclipped") else clip.subclip(start, end)


def _cover_clip_9x16(clip: Any) -> Any:
    """Resize and center-crop a video clip to fill 1080x1920 cleanly."""
    w, h = clip.size
    scale = max(REEL_WIDTH / float(w), REEL_HEIGHT / float(h))
    new_w = int(math.ceil(w * scale))
    new_h = int(math.ceil(h * scale))
    resized = clip.resized((new_w, new_h)) if hasattr(clip, "resized") else clip.resize((new_w, new_h))

    x1 = max(0, (new_w - REEL_WIDTH) // 2)
    y1 = max(0, (new_h - REEL_HEIGHT) // 2)
    if hasattr(resized, "cropped"):
        return resized.cropped(x1=x1, y1=y1, width=REEL_WIDTH, height=REEL_HEIGHT)
    return resized.crop(x1=x1, y1=y1, x2=x1 + REEL_WIDTH, y2=y1 + REEL_HEIGHT)


def _build_header_overlay(
    layout: str,
    headline: str,
    category_label: str,
    brand_name: str,
) -> np.ndarray:
    """Render top branded banner + category badge + wrapped headline as RGBA array."""
    style = LAYOUT_STYLES.get(layout, LAYOUT_STYLES["dark_navy"])
    canvas = Image.new("RGBA", (REEL_WIDTH, REEL_HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    banner_height = 410
    draw.rectangle([0, 0, REEL_WIDTH, banner_height], fill=style["bg"])

    if style["grid"]:
        grid_color = (255, 255, 255, 18)
        for x in range(0, REEL_WIDTH, 60):
            draw.line([(x, 0), (x, banner_height)], fill=grid_color, width=1)
        for y in range(0, banner_height, 60):
            draw.line([(0, y), (REEL_WIDTH, y)], fill=grid_color, width=1)

    # Bottom accent border on top banner
    draw.rectangle([0, banner_height - 8, REEL_WIDTH, banner_height], fill=style["accent"])

    # Category pill + Brand name
    pill_font = _load_font(30)
    brand_font = _load_font(28)
    pill_label = (category_label or "BRIEFING").upper()[:24]
    draw.rounded_rectangle([64, 66, 64 + max(240, len(pill_label) * 20 + 48), 124], radius=12, fill=style["accent"])
    draw.text((88, 78), pill_label, font=pill_font, fill=style["pill_text"])
    draw.text((64, 344), (brand_name or "Your News Brand").upper()[:36], font=brand_font, fill=style["accent"])

    # Wrapped headline
    title_font = _load_font(54)
    lines = textwrap.wrap((headline or "Daily Briefing").strip(), width=26)[:3]
    y_cursor = 148
    for line in lines:
        draw.text((64, y_cursor), line, font=title_font, fill=style["headline"])
        y_cursor += 64

    # Subtle bottom gradient bar so Reels UI icons never obscure captions
    draw.rectangle([0, REEL_HEIGHT - 160, REEL_WIDTH, REEL_HEIGHT], fill=(0, 0, 0, 120))
    return np.array(canvas)


def _build_caption_overlay(layout: str, chunk_text: str) -> np.ndarray:
    """Render a centered lower-third caption card as RGBA array."""
    style = LAYOUT_STYLES.get(layout, LAYOUT_STYLES["dark_navy"])
    canvas = Image.new("RGBA", (REEL_WIDTH, REEL_HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    font = _load_font(46)
    lines = textwrap.wrap(chunk_text.strip(), width=24)[:3]
    if not lines:
        return np.array(canvas)

    line_height = 58
    box_h = len(lines) * line_height + 48
    box_y1 = 1440
    box_y2 = box_y1 + box_h
    draw.rounded_rectangle([72, box_y1, REEL_WIDTH - 72, box_y2], radius=24, fill=style["caption_bg"])
    draw.rounded_rectangle([72, box_y1, 86, box_y2], radius=6, fill=style["accent"])

    y_text = box_y1 + 24
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        text_w = bbox[2] - bbox[0]
        x_text = (REEL_WIDTH - text_w) // 2
        draw.text((x_text, y_text), line, font=font, fill=style["caption_text"])
        y_text += line_height

    return np.array(canvas)


def _split_caption_chunks(text: str, words_per_chunk: int = 6) -> list[str]:
    """Split spoken script into readable timed caption chunks."""
    words = (text or "").split()
    if not words:
        return ["Follow for the full story."]
    return [
        " ".join(words[i : i + words_per_chunk])
        for i in range(0, len(words), words_per_chunk)
    ]


def render_reel_video(
    clip_paths: list[str],
    audio_path: str,
    headline: str,
    caption_text: str,
    output_path: str | Path,
    layout: str = "dark_navy",
    brand_name: str = "Your News Brand",
    category_label: str = "BRIEFING",
) -> str:
    """
    Composite a 1080x1920 vertical Reels MP4 from B-roll clips, Kokoro audio,
    dynamic layout chrome, and timed captions.
    """
    if not clip_paths:
        raise ValueError("clip_paths must contain at least 1 video clip.")
    chosen_layout = layout if layout in SUPPORTED_LAYOUTS else "dark_navy"

    VideoFileClip, AudioFileClip, ImageClip, CompositeVideoClip, concatenate_videoclips = _import_moviepy()
    out_file = Path(output_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)

    audio_clip = AudioFileClip(str(audio_path))
    total_duration = max(4.0, float(audio_clip.duration))

    opened_clips: list[Any] = []
    segment_clips: list[Any] = []
    try:
        target_clips = list(clip_paths[:3])
        while len(target_clips) < 3:
            target_clips.append(target_clips[len(target_clips) % len(clip_paths)])

        seg_duration = total_duration / len(target_clips)
        for clip_path in target_clips:
            raw = VideoFileClip(str(clip_path))
            if hasattr(raw, "without_audio"):
                raw = raw.without_audio()
            opened_clips.append(raw)

            cropped = _cover_clip_9x16(raw)
            if float(cropped.duration) >= seg_duration:
                seg = _subclip(cropped, 0, seg_duration)
            else:
                repeats = int(math.ceil(seg_duration / max(0.5, float(cropped.duration))))
                looped = concatenate_videoclips([cropped] * repeats, method="compose")
                seg = _subclip(looped, 0, seg_duration)
            segment_clips.append(seg)

        base_video = concatenate_videoclips(segment_clips, method="compose")
        base_video = _with_duration(base_video, total_duration)

        header_img = _build_header_overlay(chosen_layout, headline, category_label, brand_name)
        header_clip = _with_duration(ImageClip(header_img), total_duration)

        layers: list[Any] = [base_video, header_clip]

        chunks = _split_caption_chunks(caption_text)
        chunk_dur = total_duration / len(chunks)
        for idx, chunk in enumerate(chunks):
            cap_img = _build_caption_overlay(chosen_layout, chunk)
            cap_clip = ImageClip(cap_img)
            cap_clip = _with_duration(cap_clip, chunk_dur)
            cap_clip = _with_start(cap_clip, idx * chunk_dur)
            layers.append(cap_clip)

        final = CompositeVideoClip(layers, size=(REEL_WIDTH, REEL_HEIGHT))
        final = _with_audio(final, audio_clip)
        final = _with_duration(final, total_duration)

        final.write_videofile(
            str(out_file),
            fps=REEL_FPS,
            codec="libx264",
            audio_codec="aac",
            preset="medium",
            threads=4,
            logger=None,
        )
        return str(out_file)
    finally:
        try:
            audio_clip.close()
        except Exception:
            pass
        for c in opened_clips:
            try:
                c.close()
            except Exception:
                pass


def main() -> None:
    """CLI readiness check for Reel renderer."""
    print(f"[render_reel] Ready (size={REEL_WIDTH}x{REEL_HEIGHT}, layouts={SUPPORTED_LAYOUTS}).")


if __name__ == "__main__":
    main()
