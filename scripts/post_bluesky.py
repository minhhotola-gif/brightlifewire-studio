"""
post_bluesky.py — Publish breaking posts + external link cards to Bluesky
via atproto with MD5 deduplication in data/posted_bluesky_hashes.json.
"""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from typing import Any

import requests

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from gemini_client import generate_json
from studio_common import (
    DATA_DIR,
    append_utm,
    fetch_news_feed,
    get_site_url,
    load_channels_config,
    load_json,
    resolve_absolute_url,
    save_json,
)
from telegram_alert import send_telegram_alert

DAILY_POST_LIMIT = 6
HASHES_PATH = DATA_DIR / "posted_bluesky_hashes.json"
MAX_POST_CHARS = 280


def compute_post_md5(url_or_title: str) -> str:
    """Compute MD5 digest for Bluesky deduplication tracking."""
    return hashlib.md5((url_or_title or "").strip().encode("utf-8")).hexdigest()


def _compose_bluesky_text(article: dict[str, Any]) -> str:
    """Create a concise <= 280-char Bluesky update using Gemini (thinkingBudget=0) or fallback."""
    prompt = (
        "Write a crisp, factual Bluesky breaking-news post (180-250 chars, 2 hashtags, no URL in text) "
        f"for this story:\nTitle: {article.get('title')}\nSummary: {article.get('summary')}\n\n"
        'Return strict JSON: {"post_text": "..."}'
    )
    try:
        res = generate_json(prompt, temperature=0.4, max_output_tokens=1024)
        if isinstance(res, dict) and res.get("post_text"):
            txt = " ".join(str(res["post_text"]).split()).strip()
            if txt:
                return txt[:MAX_POST_CHARS]
    except Exception:
        pass
    base = f"{article.get('title', '').strip()} — {article.get('summary', '').strip()}".strip()
    return base[: MAX_POST_CHARS - 3] + "..." if len(base) > MAX_POST_CHARS else base


def _upload_thumb_blob(client: Any, image_url: str) -> Any:
    """Download clean article image and upload blob to Bluesky for external link card."""
    if not image_url:
        return None
    try:
        resp = requests.get(image_url, timeout=20, headers={"User-Agent": "MWN-Studio-Bot/2.0"})
        resp.raise_for_status()
        img_bytes = resp.content[:950_000]
        upload = client.upload_blob(img_bytes)
        return upload.blob
    except Exception:
        return None


def run_bluesky_publish(max_posts: int = 1) -> int:
    """Authenticate via atproto and publish breaking story + link card."""
    cfg = load_channels_config()
    bsky_cfg = cfg.get("bluesky") or {}
    handle = os.getenv("BSKY_HANDLE", "").strip()
    app_password = os.getenv("BSKY_APP_PASSWORD", "").strip()

    if not handle or not app_password:
        print("[post_bluesky] BSKY_HANDLE or BSKY_APP_PASSWORD not set; skipping.")
        return 0
    if bsky_cfg.get("enabled") is False:
        print("[post_bluesky] Bluesky disabled in config/channels.json; skipping.")
        return 0

    site_url = get_site_url(cfg)
    articles = fetch_news_feed(site_url)
    if not articles:
        print("[post_bluesky] No articles found in news.json.")
        return 0

    posted_hashes: list[str] = load_json(HASHES_PATH, default=[])
    if not isinstance(posted_hashes, list):
        posted_hashes = []
    seen = set(str(h) for h in posted_hashes)

    from atproto import Client, models

    client = Client()
    client.login(handle, app_password)

    published = 0
    for article in articles:
        if published >= min(max_posts, DAILY_POST_LIMIT):
            break
        digest = compute_post_md5(str(article.get("url") or article.get("title")))
        if digest in seen:
            continue

        try:
            post_text = _compose_bluesky_text(article)
            article_abs_url = resolve_absolute_url(site_url, str(article["url"]))
            utm_url = append_utm(
                article_abs_url,
                source="bluesky",
                medium="social",
                campaign=str(article.get("category") or "daily"),
            )
            thumb_blob = _upload_thumb_blob(client, resolve_absolute_url(site_url, str(article.get("image") or "")))
            external_embed = models.AppBskyEmbedExternal.Main(
                external=models.AppBskyEmbedExternal.External(
                    title=str(article["title"])[:200],
                    description=str(article.get("summary") or "")[:300],
                    uri=utm_url,
                    thumb=thumb_blob,
                )
            )
            client.send_post(text=post_text, embed=external_embed)
            posted_hashes.append(digest)
            seen.add(digest)
            published += 1
            print(f"[post_bluesky] Published Bluesky post for slug={article.get('slug')}.")
        except Exception as exc:
            err = f"[post_bluesky] Failed posting {article.get('slug')}: {exc}"
            print(err)
            send_telegram_alert(err)

    save_json(HASHES_PATH, posted_hashes[-1000:])
    return published


def main() -> None:
    """Entry point for Bluesky 6x daily publishing."""
    run_bluesky_publish(max_posts=1)


if __name__ == "__main__":
    main()
