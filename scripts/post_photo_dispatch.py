"""
post_photo_dispatch.py — Standalone Photo Post pipeline with 7-day clean warmup.
Days 1-6: Post clean high-engagement photos WITHOUT link comments to build Meta trust.
Day 7+: Automatically update Page website/email via Graph API (update_facebook_page_info)
and enable UTM link comments via make_post_object_id(page_id, post_id).
"""

from __future__ import annotations

import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from composio_client import ComposioClient, make_post_object_id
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

WARMUP_DAYS = 7
STATE_PATH = DATA_DIR / "photo_dispatch_state.json"


def is_warmup_complete(created_at_iso: str, today: date | None = None) -> bool:
    """Return True once the page has completed the 7-day clean warmup period."""
    raw = (created_at_iso or "").strip()
    if not raw or raw == "YYYY-MM-DD":
        return False
    current = today or date.today()
    created = date.fromisoformat(raw)
    return (current - created).days >= WARMUP_DAYS


def _build_photo_caption(article: dict[str, Any], include_cta: bool) -> str:
    """Generate a natural editorial photo caption using Gemini (thinkingBudget=0) with safe fallback."""
    cta_rule = (
        "End with a natural prompt inviting readers to check the first comment for the full report."
        if include_cta
        else "Do NOT include any URLs, links, or 'link in comments' prompts. Keep it purely conversational and informative."
    )
    prompt = (
        "Write an engaging, human-sounding Facebook Photo Post caption (2-4 concise sentences + 2-3 relevant hashtags) "
        f"summarizing this US news story:\nTitle: {article.get('title')}\nSummary: {article.get('summary')}\n\n"
        f"{cta_rule}\nReturn strict JSON: {{\"caption\": \"...\"}}"
    )
    try:
        res = generate_json(prompt, temperature=0.5, max_output_tokens=1024)
        if isinstance(res, dict) and res.get("caption"):
            return str(res["caption"]).strip()
    except Exception:
        pass
    base = f"{article.get('title', '').strip()}\n\n{article.get('summary', '').strip()}".strip()
    if include_cta:
        return f"{base}\n\nWhat do you think? Full details in the first comment."
    return base


def run_photo_dispatch() -> dict[str, Any] | None:
    """Execute one standalone Photo Dispatch post respecting the 7-day warmup gate."""
    cfg = load_channels_config()
    site_url = get_site_url(cfg)
    channel = cfg.get("photo_dispatch_channel") or {}
    page_id = str(channel.get("page_id", "")).strip()
    code = str(channel.get("code") or "us-photo-dispatch")
    warmup_days = int(channel.get("warmup_days") or WARMUP_DAYS)

    if is_placeholder_id(page_id):
        print("[post_photo_dispatch] Photo channel page_id is still a placeholder; skipping.")
        return None

    composio = ComposioClient()
    if not composio.is_configured():
        print("[post_photo_dispatch] COMPOSIO_API_KEY not set; skipping.")
        return None

    state: dict[str, Any] = load_json(
        STATE_PATH,
        default={"page_info_updated": False, "posted_slugs": [], "history": []},
    )
    if not isinstance(state, dict):
        state = {"page_info_updated": False, "posted_slugs": [], "history": []}

    created_at = str(channel.get("created_at") or "").strip()
    if not created_at or created_at == "YYYY-MM-DD":
        created_at = str(state.get("initialized_date") or date.today().isoformat())
        state["initialized_date"] = created_at
        save_json(STATE_PATH, state)

    warmup_done = (date.today() - date.fromisoformat(created_at)).days >= warmup_days

    articles = fetch_news_feed(site_url)
    posted_slugs = set(str(s) for s in (state.get("posted_slugs") or []))
    candidate = next(
        (
            art
            for art in articles
            if str(art.get("slug", "")) not in posted_slugs and str(art.get("image", "")).strip()
        ),
        None,
    )
    if not candidate:
        print("[post_photo_dispatch] No unposted stories with clean image found.")
        return None

    image_url = resolve_absolute_url(site_url, str(candidate["image"]))
    caption = _build_photo_caption(candidate, include_cta=warmup_done)

    try:
        if warmup_done and not state.get("page_info_updated"):
            website = str(channel.get("website") or site_url)
            email = str(channel.get("email") or cfg.get("contact_email") or "contact@your-domain.com")
            composio.update_facebook_page_info(page_id=page_id, website=website, emails=[email])
            state["page_info_updated"] = True

        pub_resp = composio.publish_facebook_photo(page_id=page_id, image_url=image_url, caption=caption)
        post_id = str(pub_resp.get("post_id") or pub_resp.get("id") or "").strip()
        object_id = make_post_object_id(page_id, post_id) if post_id else ""

        comment_posted = False
        if warmup_done and post_id:
            article_abs_url = resolve_absolute_url(site_url, str(candidate["url"]))
            utm_link = append_utm(
                article_abs_url,
                source="facebook",
                medium="photo",
                campaign=code,
            )
            composio.post_facebook_comment(
                page_id=page_id,
                post_id=post_id,
                message=f"Read the full report: {utm_link}",
            )
            comment_posted = True

        slug = str(candidate.get("slug") or candidate.get("url"))
        state.setdefault("posted_slugs", []).append(slug)
        entry = {
            "slug": slug,
            "page_id": page_id,
            "post_id": post_id,
            "object_id": object_id,
            "warmup_complete": warmup_done,
            "comment_posted": comment_posted,
            "published_at": datetime.now(timezone.utc).isoformat(),
        }
        state.setdefault("history", []).append(entry)
        save_json(STATE_PATH, state)
        print(
            f"[post_photo_dispatch] Published photo post={post_id} "
            f"(warmup_complete={warmup_done}, link_comment={comment_posted})."
        )
        return entry
    except Exception as exc:
        err = f"[post_photo_dispatch] Error publishing photo dispatch: {exc}"
        print(err)
        send_telegram_alert(err)
        return None


def main() -> None:
    """Entry point for standalone Photo Post dispatch."""
    run_photo_dispatch()


if __name__ == "__main__":
    main()
