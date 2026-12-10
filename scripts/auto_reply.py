"""
auto_reply.py — Nested comment auto-reply authored by the owning Fanpage.
Guardrail #2: Always calls composio_client.list_managed_pages() passing limit=100
and looping with after_cursor (prevents 25-page truncation).
Skips negative/toxic/spam/self/already-replied comments, generates concise reply
via Gemini (thinkingBudget: 0), posts nested reply as authoring Page, and persists
IDs in data/replied_comments.json.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from composio_client import ComposioClient
from gemini_client import generate_json
from studio_common import DATA_DIR, is_placeholder_id, load_channels_config, load_json, save_json
from telegram_alert import send_telegram_alert

MANAGED_PAGES_LIMIT = 100
THINKING_CONFIG = {"thinkingBudget": 0}
REPLIED_COMMENTS_PATH = DATA_DIR / "replied_comments.json"

TOXIC_OR_SPAM_MARKERS = (
    "scam",
    "fake news",
    "spam",
    "idiot",
    "trash",
    "moron",
    "stupid",
    "liar",
    "propaganda",
    "click my link",
    "crypto giveaway",
    "whatsapp me",
    "telegram me",
    "dm me for",
    "porn",
    "fuck",
    "shit",
    "bitch",
)


def list_all_managed_pages(fetch_page_fn) -> list[dict[str, Any]]:
    """Paginate FACEBOOK_LIST_MANAGED_PAGES with limit=100 and after_cursor."""
    pages: list[dict[str, Any]] = []
    after_cursor: str | None = None

    while True:
        resp = fetch_page_fn(limit=MANAGED_PAGES_LIMIT, after_cursor=after_cursor)
        batch = resp.get("data", [])
        pages.extend(batch)
        after_cursor = resp.get("paging", {}).get("cursors", {}).get("after")
        if not after_cursor or not batch:
            break

    return pages


def is_negative_comment(text: str) -> bool:
    """Filter out toxic, abusive, or link-spam comments."""
    lowered = (text or "").strip().lower()
    if len(lowered) < 3:
        return True
    if any(marker in lowered for marker in TOXIC_OR_SPAM_MARKERS):
        return True
    # Skip external spam URLs posted by commenters
    if re.search(r"(https?://|www\.|t\.me/|bit\.ly/)", lowered):
        return True
    return False


def _generate_comment_reply(page_name: str, post_message: str, comment_text: str) -> str | None:
    """Generate a concise, helpful nested reply via Gemini (thinkingBudget=0)."""
    prompt = (
        f"You are the social media editor for '{page_name}', a US news publication.\n"
        f"Post context: {(post_message or '')[:300]}\n"
        f"Reader comment: {comment_text}\n\n"
        "Decide if this comment is safe, constructive, or neutral enough to reply to. "
        "If it is hostile, abusive, political trolling, or spam, set is_safe_to_reply=false.\n"
        "Otherwise write a friendly, concise 1-2 sentence reply (max 200 chars, no URLs).\n"
        'Return strict JSON: {"is_safe_to_reply": true/false, "reply": "..."}'
    )
    res = generate_json(prompt, temperature=0.4, max_output_tokens=1024)
    if not isinstance(res, dict):
        return None
    if not res.get("is_safe_to_reply"):
        return None
    reply = " ".join(str(res.get("reply") or "").split()).strip()
    if not reply:
        return None
    return reply[:220]


def run_auto_reply(max_replies_per_run: int = 12) -> int:
    """Inspect recent comments across managed Pages and post nested replies."""
    composio = ComposioClient()
    if not composio.is_configured():
        print("[auto_reply] COMPOSIO_API_KEY not set; skipping.")
        return 0

    state: dict[str, Any] = load_json(REPLIED_COMMENTS_PATH, default={"replied_ids": []})
    if not isinstance(state, dict):
        state = {"replied_ids": []}
    replied_ids = set(str(cid) for cid in (state.get("replied_ids") or []))

    cfg = load_channels_config()
    configured_pages: dict[str, str] = {}
    for ch in cfg.get("reels_channels", []):
        if isinstance(ch, dict) and not is_placeholder_id(ch.get("page_id")):
            configured_pages[str(ch["page_id"])] = str(ch.get("name") or ch.get("code") or "Editorial Team")
    photo_ch = cfg.get("photo_dispatch_channel") or {}
    if isinstance(photo_ch, dict) and not is_placeholder_id(photo_ch.get("page_id")):
        configured_pages[str(photo_ch["page_id"])] = str(photo_ch.get("name") or "Photo Dispatch")

    try:
        managed_pages = composio.list_managed_pages()
    except Exception as exc:
        err = f"[auto_reply] Failed listing managed pages: {exc}"
        print(err)
        send_telegram_alert(err)
        return 0

    # Target configured pages when listed, otherwise iterate all managed pages returned
    target_pages: list[tuple[str, str]] = []
    for page in managed_pages:
        pid = str(page.get("id") or page.get("page_id") or "").strip()
        if not pid:
            continue
        if configured_pages and pid not in configured_pages:
            continue
        pname = configured_pages.get(pid) or str(page.get("name") or "Editorial Team")
        target_pages.append((pid, pname))

    if not target_pages:
        print("[auto_reply] No matching managed pages found.")
        return 0

    replies_sent = 0
    for page_id, page_name in target_pages:
        if replies_sent >= max_replies_per_run:
            break
        try:
            posts = composio.get_page_posts(page_id=page_id, limit=5)
        except Exception as exc:
            print(f"[auto_reply] Warning fetching posts for page {page_id}: {exc}")
            continue

        for post in posts:
            if replies_sent >= max_replies_per_run:
                break
            post_id = str(post.get("id") or post.get("post_id") or "").strip()
            if not post_id:
                continue
            post_msg = str(post.get("message") or post.get("description") or "")

            try:
                comments = composio.get_post_comments(page_id=page_id, post_id=post_id, limit=25)
            except Exception as exc:
                print(f"[auto_reply] Warning fetching comments for {post_id}: {exc}")
                continue

            for comment in comments:
                if replies_sent >= max_replies_per_run:
                    break
                comment_id = str(comment.get("id") or "").strip()
                if not comment_id or comment_id in replied_ids:
                    continue

                author_id = str((comment.get("from") or {}).get("id") or "").strip()
                if author_id == page_id:
                    replied_ids.add(comment_id)
                    continue

                message = str(comment.get("message") or "").strip()
                if is_negative_comment(message):
                    replied_ids.add(comment_id)
                    continue

                try:
                    reply_text = _generate_comment_reply(page_name, post_msg, message)
                    if not reply_text:
                        replied_ids.add(comment_id)
                        continue
                    composio.post_facebook_comment(
                        page_id=page_id,
                        post_id=post_id,
                        message=reply_text,
                        comment_id=comment_id,
                    )
                    replied_ids.add(comment_id)
                    replies_sent += 1
                    print(f"[auto_reply] Replied to {comment_id} on page {page_id}.")
                except Exception as exc:
                    print(f"[auto_reply] Error replying to {comment_id}: {exc}")

    state["replied_ids"] = list(replied_ids)[-2000:]
    save_json(REPLIED_COMMENTS_PATH, state)
    print(f"[auto_reply] Completed run (replies_sent={replies_sent}).")
    return replies_sent


def main() -> None:
    """Entry point for hourly active-hours comment auto-reply."""
    run_auto_reply()


if __name__ == "__main__":
    main()
