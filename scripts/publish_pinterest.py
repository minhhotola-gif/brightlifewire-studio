"""
publish_pinterest.py — Publish clean 1000x1500 Pin cards with <= 480-char SEO descriptions
linking back to the main site via Composio.
"""

from __future__ import annotations

import base64
import hashlib
import io
import sys
import textwrap
from pathlib import Path
from typing import Any

import requests
from PIL import Image, ImageDraw, ImageFont

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from composio_client import ComposioClient
from gemini_client import generate_json
from studio_common import (
    DATA_DIR,
    append_utm,
    fetch_news_feed,
    get_site_url,
    is_placeholder_id,
    load_channels_config,
    load_json,
    resolve_absolute_url,
    save_json,
)
from telegram_alert import send_telegram_alert

DAILY_PIN_LIMIT = 4
MAX_DESCRIPTION_LEN = 480
PIN_WIDTH = 1000
PIN_HEIGHT = 1500
HASHES_PATH = DATA_DIR / "posted_pinterest_hashes.json"

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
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


def format_pin_description(text: str) -> str:
    """Truncate description safely within Pinterest's 480-character target."""
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= MAX_DESCRIPTION_LEN:
        return cleaned
    return cleaned[: MAX_DESCRIPTION_LEN - 3].rstrip() + "..."


def _compute_hash(article: dict[str, Any]) -> str:
    key = str(article.get("slug") or article.get("url") or article.get("title") or "")
    return hashlib.md5(key.strip().encode("utf-8")).hexdigest()


def _download_hero_image(image_url: str) -> Image.Image | None:
    if not image_url:
        return None
    try:
        resp = requests.get(image_url, timeout=20, headers={"User-Agent": "MWN-Studio-Bot/2.0"})
        resp.raise_for_status()
        return Image.open(io.BytesIO(resp.content)).convert("RGB")
    except Exception:
        return None


def render_pin_card(article: dict[str, Any], site_url: str, brand_name: str) -> bytes:
    """Render a crisp 1000x1500 vertical Pinterest Pin JPEG in memory."""
    canvas = Image.new("RGB", (PIN_WIDTH, PIN_HEIGHT), (15, 23, 42))
    draw = ImageDraw.Draw(canvas)

    img_url = resolve_absolute_url(site_url, str(article.get("image") or ""))
    hero = _download_hero_image(img_url)
    hero_h = 720
    if hero is not None:
        # Center-crop cover into 1000x720
        src_w, src_h = hero.size
        scale = max(PIN_WIDTH / float(src_w), hero_h / float(src_h))
        resized = hero.resize((int(src_w * scale) + 1, int(src_h * scale) + 1), Image.Resampling.LANCZOS)
        left = max(0, (resized.width - PIN_WIDTH) // 2)
        top = max(0, (resized.height - hero_h) // 2)
        cropped = resized.crop((left, top, left + PIN_WIDTH, top + hero_h))
        canvas.paste(cropped, (0, 0))
    else:
        draw.rectangle([0, 0, PIN_WIDTH, hero_h], fill=(30, 41, 59))

    # Accent divider
    draw.rectangle([0, hero_h, PIN_WIDTH, hero_h + 12], fill=(56, 189, 248))

    # Category pill
    cat_label = str(article.get("category") or "US NEWS").replace("-", " ").upper()[:28]
    cat_font = _load_font(28)
    draw.rounded_rectangle([64, hero_h + 48, 64 + max(220, len(cat_label) * 19 + 44), hero_h + 104], radius=12, fill=(56, 189, 248))
    draw.text((86, hero_h + 60), cat_label, font=cat_font, fill=(15, 23, 42))

    # Headline
    title_font = _load_font(50)
    lines = textwrap.wrap(str(article.get("title") or "").strip(), width=28)[:4]
    y_cursor = hero_h + 136
    for line in lines:
        draw.text((64, y_cursor), line, font=title_font, fill=(248, 250, 252))
        y_cursor += 64

    # Summary snippet
    summary_font = _load_font(30)
    summary_lines = textwrap.wrap(str(article.get("summary") or "").strip(), width=46)[:3]
    y_cursor += 20
    for sline in summary_lines:
        draw.text((64, y_cursor), sline, font=summary_font, fill=(203, 213, 225))
        y_cursor += 42

    # Footer bar
    domain_label = site_url.replace("https://", "").replace("http://", "").strip("/")
    footer_font = _load_font(28)
    draw.rectangle([0, PIN_HEIGHT - 100, PIN_WIDTH, PIN_HEIGHT], fill=(11, 19, 43))
    draw.text((64, PIN_HEIGHT - 66), f"{brand_name}  •  {domain_label}".upper()[:52], font=footer_font, fill=(56, 189, 248))

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=88, optimize=True)
    return buf.getvalue()


def _generate_seo_description(article: dict[str, Any]) -> str:
    """Generate <= 480-char SEO Pin description via Gemini (thinkingBudget=0)."""
    prompt = (
        "Write an SEO-optimized Pinterest Pin description (300 to 460 characters total, complete sentences, "
        "natural US search keywords, 3 hashtags at the end, encouraging readers to click through for the full guide).\n\n"
        f"Title: {article.get('title')}\n"
        f"Summary: {article.get('summary')}\n"
        f"Category: {article.get('category')}\n\n"
        'Return strict JSON: {"description": "..."}'
    )
    try:
        res = generate_json(prompt, temperature=0.4, max_output_tokens=1024)
        if isinstance(res, dict) and res.get("description"):
            return format_pin_description(str(res["description"]))
    except Exception:
        pass
    fallback = f"{article.get('title', '')}. {article.get('summary', '')} Read the full breakdown and actionable tips."
    return format_pin_description(fallback)


def run_pinterest_publish(max_pins: int = 1) -> int:
    """Publish 1 Pin per 4x-daily run (up to DAILY_PIN_LIMIT/day)."""
    cfg = load_channels_config()
    pin_cfg = cfg.get("pinterest") or {}
    if not pin_cfg.get("enabled", False):
        print("[publish_pinterest] Pinterest disabled in config/channels.json; skipping.")
        return 0

    board_id = str(pin_cfg.get("board_id") or "").strip()
    if is_placeholder_id(board_id):
        print("[publish_pinterest] Pinterest board_id is still a placeholder; skipping.")
        return 0

    composio = ComposioClient()
    if not composio.is_configured():
        print("[publish_pinterest] COMPOSIO_API_KEY not set; skipping.")
        return 0

    site_url = get_site_url(cfg)
    brand_name = str(cfg.get("brand_name") or "Your News Brand")
    articles = fetch_news_feed(site_url)
    if not articles:
        print("[publish_pinterest] No articles found in news.json.")
        return 0

    posted_hashes: list[str] = load_json(HASHES_PATH, default=[])
    if not isinstance(posted_hashes, list):
        posted_hashes = []
    seen = set(str(h) for h in posted_hashes)

    published = 0
    for article in articles:
        if published >= min(max_pins, DAILY_PIN_LIMIT):
            break
        digest = _compute_hash(article)
        if digest in seen:
            continue

        try:
            pin_bytes = render_pin_card(article, site_url, brand_name)
            pin_b64 = base64.b64encode(pin_bytes).decode("ascii")
            desc = _generate_seo_description(article)
            article_abs_url = resolve_absolute_url(site_url, str(article["url"]))
            utm_link = append_utm(
                article_abs_url,
                source="pinterest",
                medium="social",
                campaign=str(article.get("category") or "pin"),
            )
            composio.publish_pinterest_pin(
                board_id=board_id,
                title=str(article["title"])[:100],
                description=desc,
                link=utm_link,
                image_base64=pin_b64,
            )
            posted_hashes.append(digest)
            seen.add(digest)
            published += 1
            print(f"[publish_pinterest] Published Pin for slug={article.get('slug')}.")
        except Exception as exc:
            err = f"[publish_pinterest] Failed publishing Pin for {article.get('slug')}: {exc}"
            print(err)
            send_telegram_alert(err)

    save_json(HASHES_PATH, posted_hashes[-1000:])
    return published


def main() -> None:
    """Entry point for Pinterest 4x daily publishing."""
    run_pinterest_publish(max_pins=1)


if __name__ == "__main__":
    main()
