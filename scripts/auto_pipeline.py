"""
auto_pipeline.py — Orchestrate Reels generation and publishing across configured Fanpages.
Reads WEB_SITE_URL/data/news.json, config/channels.json, and data/winning_strategy.json.
Generates script + B-roll queries via Gemini (thinkingBudget: 0), synthesizes Kokoro WAV,
fetches 3 B-roll clips, renders 9:16 Reel MP4, uploads temp MP4 to GitHub Release asset,
publishes Reel via Composio, and attaches first UTM comment using make_post_object_id(page_id, post_id).
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from composio_client import ComposioClient, make_post_object_id
from fetch_broll import fetch_broll_clips
from gemini_client import generate_json
from render_reel import SUPPORTED_LAYOUTS, render_reel_video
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
from tts_kokoro import synthesize_speech

POSTED_REELS_PATH = DATA_DIR / "posted_reels.json"
WINNING_STRATEGY_PATH = DATA_DIR / "winning_strategy.json"
TEMP_RELEASE_TAG = os.getenv("REELS_TEMP_RELEASE_TAG", "reels-temp-assets")


def _select_article_for_channel(
    articles: list[dict[str, Any]],
    channel: dict[str, Any],
    posted_records: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Pick the freshest article matching the channel category that has not yet been posted there."""
    code = str(channel.get("code", ""))
    category = str(channel.get("category") or code)
    already_posted = {
        str(rec.get("slug"))
        for rec in posted_records
        if isinstance(rec, dict) and str(rec.get("channel_code")) == code and rec.get("slug")
    }

    category_matches = [
        art
        for art in articles
        if str(art.get("category", "")).strip() == category
        and str(art.get("slug", "")) not in already_posted
    ]
    if category_matches:
        return category_matches[0]

    fallback_matches = [
        art for art in articles if str(art.get("slug", "")) not in already_posted
    ]
    return fallback_matches[0] if fallback_matches else None


def _resolve_layout_and_voice(
    channel: dict[str, Any],
    strategy: dict[str, Any],
) -> tuple[str, str]:
    """Use winning_strategy.json override if present; otherwise channel defaults."""
    code = str(channel.get("code", ""))
    per_channel = (strategy.get("per_channel_best") or {}).get(code, {})
    layout = str(per_channel.get("layout") or channel.get("theme") or "dark_navy")
    if layout not in SUPPORTED_LAYOUTS:
        layout = "dark_navy"
    voice = str(per_channel.get("voice") or channel.get("voice") or "af_bella")
    return layout, voice


def _generate_reel_script(article: dict[str, Any], channel: dict[str, Any]) -> dict[str, Any]:
    """Call Gemini (thinkingBudget=0 via generate_json) to produce script + B-roll queries."""
    prompt = (
        "You are a senior short-form US news video producer. Write a punchy 35-45 second "
        "vertical Facebook Reel script based on this news item.\n\n"
        f"Channel Name: {channel.get('name')}\n"
        f"Channel Angle: {channel.get('angle')}\n"
        f"Article Title: {article.get('title')}\n"
        f"Article Summary: {article.get('summary')}\n"
        f"Source: {article.get('source_name', 'US News')}\n\n"
        "Return strict JSON with keys:\n"
        '- "headline_overlay": max 60 chars, bold curiosity-driving title\n'
        '- "spoken_script": 85-120 words, natural spoken American English, starts with a 2-second hook, '
        'ends with a subtle CTA like "Full breakdown in the comments."\n'
        '- "caption": 1-2 engaging sentences + 3-4 hashtags (NO URLs in caption)\n'
        '- "broll_queries": array of exactly 3 short 2-4 word English stock video search queries\n'
    )
    data = generate_json(prompt, temperature=0.45, max_output_tokens=1024)
    if not isinstance(data, dict):
        raise ValueError("Gemini returned non-object JSON for Reel script.")

    queries = data.get("broll_queries") or []
    if not isinstance(queries, list) or len(queries) < 3:
        queries = [str(article.get("category", "news")).replace("-", " "), "modern city skyline", "digital data"]

    return {
        "headline_overlay": str(data.get("headline_overlay") or article.get("title", ""))[:65],
        "spoken_script": str(data.get("spoken_script") or article.get("summary") or article.get("title", "")),
        "caption": str(data.get("caption") or article.get("title", "")),
        "broll_queries": [str(q) for q in queries[:3]],
    }


def _upload_temp_release_asset(mp4_path: Path) -> tuple[str, int | None]:
    """
    Upload temporary MP4 to a GitHub Release asset using GITHUB_TOKEN + GITHUB_REPOSITORY
    so Meta/Composio can ingest a public HTTPS video_url.
    """
    token = os.getenv("GITHUB_TOKEN", "").strip()
    repo = os.getenv("GITHUB_REPOSITORY", "").strip()
    if not token or not repo:
        raise RuntimeError("GITHUB_TOKEN and GITHUB_REPOSITORY are required to host temporary Reel MP4.")

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
    }
    release_api = f"https://api.github.com/repos/{repo}/releases"
    rel_resp = requests.get(f"{release_api}/tags/{TEMP_RELEASE_TAG}", headers=headers, timeout=25)

    if rel_resp.status_code == 404:
        create_resp = requests.post(
            release_api,
            headers=headers,
            json={
                "tag_name": TEMP_RELEASE_TAG,
                "name": "Temporary Reels Media Assets",
                "body": "Auto-managed temporary MP4 storage; assets older than 24h are deleted.",
                "draft": False,
                "prerelease": True,
            },
            timeout=25,
        )
        create_resp.raise_for_status()
        release_data = create_resp.json()
    else:
        rel_resp.raise_for_status()
        release_data = rel_resp.json()

    upload_url_template = str(release_data["upload_url"])
    upload_url = upload_url_template.split("{")[0]
    asset_name = mp4_path.name

    with mp4_path.open("rb") as fh:
        up_resp = requests.post(
            upload_url,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "video/mp4",
                "Accept": "application/vnd.github+json",
            },
            params={"name": asset_name},
            data=fh,
            timeout=180,
        )
    up_resp.raise_for_status()
    asset = up_resp.json()
    return str(asset["browser_download_url"]), asset.get("id")


def run_reels_pipeline(target_channel_code: str | None = None, max_per_run: int = 2) -> list[dict[str, Any]]:
    """Generate and publish Reels for configured channels."""
    cfg = load_channels_config()
    site_url = get_site_url(cfg)
    brand_name = str(cfg.get("brand_name") or "Your News Brand")
    channels = [c for c in cfg.get("reels_channels", []) if isinstance(c, dict)]
    if target_channel_code:
        channels = [c for c in channels if c.get("code") == target_channel_code]

    if not channels:
        print("[auto_pipeline] No matching reels_channels configured.")
        return []

    articles = fetch_news_feed(site_url)
    if not articles:
        print("[auto_pipeline] No articles available from news.json; skipping run.")
        return []

    posted_records: list[dict[str, Any]] = load_json(POSTED_REELS_PATH, default=[])
    if not isinstance(posted_records, list):
        posted_records = []
    strategy: dict[str, Any] = load_json(WINNING_STRATEGY_PATH, default={})
    if not isinstance(strategy, dict):
        strategy = {}

    composio = ComposioClient()
    if not composio.is_configured():
        print("[auto_pipeline] COMPOSIO_API_KEY not set; skipping publish run.")
        return []

    # Rotate channels fairly based on least-recently-posted
    last_posted_at: dict[str, str] = {}
    for rec in posted_records:
        if isinstance(rec, dict) and rec.get("channel_code"):
            last_posted_at[str(rec["channel_code"])] = str(rec.get("published_at", ""))
    channels.sort(key=lambda ch: last_posted_at.get(str(ch.get("code")), ""))

    published_results: list[dict[str, Any]] = []
    for channel in channels:
        if len(published_results) >= max_per_run:
            break
        code = str(channel.get("code", ""))
        page_id = str(channel.get("page_id", "")).strip()
        if is_placeholder_id(page_id):
            print(f"[auto_pipeline] Skipping {code}: placeholder page_id.")
            continue

        article = _select_article_for_channel(articles, channel, posted_records)
        if not article:
            print(f"[auto_pipeline] Skipping {code}: no unposted articles.")
            continue

        layout, voice = _resolve_layout_and_voice(channel, strategy)
        work_dir = Path(tempfile.mkdtemp(prefix=f"reel_{code}_"))
        try:
            script = _generate_reel_script(article, channel)
            wav_path, duration_sec = synthesize_speech(
                script["spoken_script"],
                voice=voice,
                output_path=work_dir / "narration.wav",
            )
            broll_paths = fetch_broll_clips(script["broll_queries"], output_dir=work_dir / "broll")
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            mp4_path = work_dir / f"{code}_{article.get('slug', 'story')[:40]}_{stamp}.mp4"

            render_reel_video(
                clip_paths=broll_paths,
                audio_path=wav_path,
                headline=script["headline_overlay"],
                caption_text=script["spoken_script"],
                output_path=mp4_path,
                layout=layout,
                brand_name=brand_name,
                category_label=code.replace("-", " "),
            )

            video_url, asset_id = _upload_temp_release_asset(mp4_path)
            pub_resp = composio.publish_facebook_reel(
                page_id=page_id,
                video_url=video_url,
                description=script["caption"],
            )
            post_id = str(pub_resp.get("post_id") or pub_resp.get("id") or "").strip()
            object_id = make_post_object_id(page_id, post_id) if post_id else ""

            if post_id:
                article_abs_url = resolve_absolute_url(site_url, str(article["url"]))
                utm_link = append_utm(
                    article_abs_url,
                    source="facebook",
                    medium="reels",
                    campaign=code,
                )
                comment_msg = f"Read the full story and sources here: {utm_link}"
                composio.post_facebook_comment(page_id=page_id, post_id=post_id, message=comment_msg)

            record = {
                "channel_code": code,
                "page_id": page_id,
                "slug": article.get("slug"),
                "title": article.get("title"),
                "post_id": post_id,
                "object_id": object_id,
                "layout": layout,
                "voice": voice,
                "duration_sec": duration_sec,
                "release_asset_id": asset_id,
                "published_at": datetime.now(timezone.utc).isoformat(),
            }
            posted_records.append(record)
            published_results.append(record)
            save_json(POSTED_REELS_PATH, posted_records)
            print(f"[auto_pipeline] Published Reel for {code}: post_id={post_id}, object_id={object_id}")
        except Exception as exc:
            err_msg = f"[auto_pipeline] Failed Reel for {code} ({article.get('slug')}): {exc}"
            print(err_msg)
            send_telegram_alert(err_msg)
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    return published_results


def main() -> None:
    parser = argparse.ArgumentParser(description="Run MWN V2.0 Facebook Reels pipeline.")
    parser.add_argument("--channel", default=os.getenv("CHANNEL_CODE", "").strip() or None)
    parser.add_argument("--max-reels", type=int, default=int(os.getenv("MAX_REELS_PER_RUN", "2")))
    args = parser.parse_args()
    run_reels_pipeline(target_channel_code=args.channel, max_per_run=args.max_reels)


if __name__ == "__main__":
    main()
