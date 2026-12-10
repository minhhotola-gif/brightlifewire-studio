"""
composio_client.py — REST client for Composio Facebook & Pinterest actions.
Guardrail #2:
  - list_managed_pages() always passes limit=100 and loops with after_cursor.
  - make_post_object_id(page_id, post_id) always returns '{page_id}_{post_id}' for
    page-authored first comments and link previews.
"""

from __future__ import annotations

import os
from typing import Any

import requests

try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:
    pass

COMPOSIO_BASE_URL = os.getenv("COMPOSIO_BASE_URL", "https://backend.composio.dev/api/v2").rstrip("/")
MANAGED_PAGES_LIMIT = 100
DEFAULT_TIMEOUT = 45


class ComposioClientError(RuntimeError):
    """Raised when a Composio REST call fails."""


def make_post_object_id(page_id: str, post_id: str) -> str:
    """Return Graph API composite object ID '{page_id}_{post_id}' for page comments."""
    clean_page = str(page_id).strip()
    clean_post = str(post_id).strip()
    if not clean_page:
        return clean_post
    if not clean_post:
        return clean_page
    if "_" in clean_post and clean_post.startswith(f"{clean_page}_"):
        return clean_post
    return f"{clean_page}_{clean_post}"


def _unwrap_composio_data(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize Composio v2 action execution envelopes into a dict."""
    if not isinstance(payload, dict):
        return {"raw": payload}
    for key in ("data", "response_data", "result"):
        nested = payload.get(key)
        if isinstance(nested, dict):
            # Some actions double-wrap {"data": {"data": [...]}}
            if "data" in nested and ("paging" in nested or isinstance(nested["data"], list)):
                return nested
            if "id" in nested or "post_id" in nested or "data" in nested or "paging" in nested:
                return nested
    return payload


class ComposioClient:
    """Minimal production REST wrapper over Composio Actions API."""

    def __init__(
        self,
        api_key: str | None = None,
        entity_id: str | None = None,
        base_url: str = COMPOSIO_BASE_URL,
    ) -> None:
        self.api_key = (api_key or os.getenv("COMPOSIO_API_KEY", "")).strip()
        self.entity_id = (entity_id or os.getenv("COMPOSIO_ENTITY_ID", "default")).strip()
        self.base_url = base_url.rstrip("/")

    def is_configured(self) -> bool:
        """Return True when COMPOSIO_API_KEY is present."""
        return bool(self.api_key)

    def _headers(self) -> dict[str, str]:
        if not self.api_key:
            raise ComposioClientError("COMPOSIO_API_KEY is not set.")
        return {
            "x-api-key": self.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def execute_action(
        self,
        action_name: str,
        input_params: dict[str, Any] | None = None,
        connected_account_id: str | None = None,
    ) -> dict[str, Any]:
        """Execute a Composio action via POST /api/v2/actions/{action_name}/execute."""
        url = f"{self.base_url}/actions/{action_name}/execute"
        body: dict[str, Any] = {
            "input": input_params or {},
            "entityId": self.entity_id,
        }
        if connected_account_id:
            body["connectedAccountId"] = connected_account_id

        resp = requests.post(url, headers=self._headers(), json=body, timeout=DEFAULT_TIMEOUT)
        if resp.status_code >= 400:
            raise ComposioClientError(
                f"Composio action {action_name} failed ({resp.status_code}): {resp.text[:400]}"
            )
        raw = resp.json()
        if isinstance(raw, dict) and raw.get("successful") is False:
            raise ComposioClientError(f"Composio action {action_name} error: {raw.get('error') or raw}")
        return _unwrap_composio_data(raw)

    def list_managed_pages(self) -> list[dict[str, Any]]:
        """
        Guardrail #2: Call FACEBOOK_LIST_MANAGED_PAGES with limit=100 and loop
        using after_cursor until all pages are retrieved (prevents 25-page cutoff).
        """
        pages: list[dict[str, Any]] = []
        after_cursor: str | None = None
        seen_cursors: set[str] = set()

        while True:
            params: dict[str, Any] = {"limit": MANAGED_PAGES_LIMIT}
            if after_cursor:
                params["after_cursor"] = after_cursor

            resp = self.execute_action("FACEBOOK_LIST_MANAGED_PAGES", params)
            batch = resp.get("data") or resp.get("pages") or []
            if isinstance(batch, list):
                pages.extend(item for item in batch if isinstance(item, dict))

            paging = resp.get("paging") or {}
            cursors = paging.get("cursors") or {}
            next_cursor = cursors.get("after") or resp.get("after_cursor")
            if not next_cursor or not batch or next_cursor in seen_cursors:
                break
            seen_cursors.add(next_cursor)
            after_cursor = str(next_cursor)

        return pages

    def publish_facebook_reel(
        self,
        page_id: str,
        video_url: str,
        description: str,
    ) -> dict[str, Any]:
        """Publish a Facebook Reel to a managed Page using a public MP4 URL."""
        params = {
            "page_id": str(page_id).strip(),
            "video_url": video_url,
            "description": description,
        }
        return self.execute_action("FACEBOOK_CREATE_VIDEO_STORY_OR_REEL", params)

    def publish_facebook_photo(
        self,
        page_id: str,
        image_url: str,
        caption: str,
    ) -> dict[str, Any]:
        """Publish a clean Photo Post to a managed Facebook Page."""
        params = {
            "page_id": str(page_id).strip(),
            "url": image_url,
            "caption": caption,
            "published": True,
        }
        return self.execute_action("FACEBOOK_CREATE_PHOTO_POST", params)

    def post_facebook_comment(
        self,
        page_id: str,
        post_id: str,
        message: str,
        comment_id: str | None = None,
    ) -> dict[str, Any]:
        """
        Post a Facebook comment or nested reply as the authoring Page.
        Guardrail #2: First comments on posts/Reels always use '{page_id}_{post_id}'.
        """
        target_id = str(comment_id).strip() if comment_id else make_post_object_id(page_id, post_id)
        params = {
            "page_id": str(page_id).strip(),
            "object_id": target_id,
            "post_id": target_id,
            "message": message,
        }
        return self.execute_action("FACEBOOK_CREATE_COMMENT", params)

    def update_facebook_page_info(
        self,
        page_id: str,
        website: str | None = None,
        emails: list[str] | None = None,
        about: str | None = None,
    ) -> dict[str, Any]:
        """Update Page website/email/about via Graph API after warmup completes."""
        params: dict[str, Any] = {"page_id": str(page_id).strip()}
        if website:
            params["website"] = website
        if emails:
            params["emails"] = emails
        if about:
            params["about"] = about
        return self.execute_action("FACEBOOK_UPDATE_PAGE_DETAILS", params)

    def get_page_posts(self, page_id: str, limit: int = 10) -> list[dict[str, Any]]:
        """Fetch recent posts for a managed Facebook Page."""
        resp = self.execute_action(
            "FACEBOOK_GET_PAGE_POSTS",
            {"page_id": str(page_id).strip(), "limit": limit},
        )
        data = resp.get("data") or resp.get("posts") or []
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []

    def get_post_comments(self, page_id: str, post_id: str, limit: int = 25) -> list[dict[str, Any]]:
        """Fetch comments on a Page post using composite object ID."""
        object_id = make_post_object_id(page_id, post_id)
        resp = self.execute_action(
            "FACEBOOK_GET_POST_COMMENTS",
            {"page_id": str(page_id).strip(), "object_id": object_id, "post_id": object_id, "limit": limit},
        )
        data = resp.get("data") or resp.get("comments") or []
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []

    def get_page_insights(
        self,
        page_id: str,
        metrics: list[str] | None = None,
        period: str = "days_28",
    ) -> dict[str, Any]:
        """Fetch basic Fanpage insights (impressions, engaged users, video views)."""
        metric_list = metrics or [
            "page_impressions",
            "page_post_engagements",
            "page_video_views",
            "page_follows",
        ]
        return self.execute_action(
            "FACEBOOK_GET_PAGE_INSIGHTS",
            {
                "page_id": str(page_id).strip(),
                "metric": ",".join(metric_list),
                "period": period,
            },
        )

    def publish_pinterest_pin(
        self,
        board_id: str,
        title: str,
        description: str,
        link: str,
        image_url: str | None = None,
        image_base64: str | None = None,
    ) -> dict[str, Any]:
        """Publish a Pinterest Pin via Composio."""
        params: dict[str, Any] = {
            "board_id": str(board_id).strip(),
            "title": title[:100],
            "description": description[:480],
            "link": link,
        }
        if image_url:
            params["media_source"] = {"source_type": "image_url", "url": image_url}
            params["image_url"] = image_url
        elif image_base64:
            params["media_source"] = {
                "source_type": "image_base64",
                "content_type": "image/jpeg",
                "data": image_base64,
            }
        return self.execute_action("PINTEREST_CREATE_PIN", params)


def _default_client() -> ComposioClient:
    return ComposioClient()


def list_managed_pages() -> list[dict[str, Any]]:
    """Module-level convenience wrapper for paginated FACEBOOK_LIST_MANAGED_PAGES."""
    return _default_client().list_managed_pages()


def post_facebook_comment(
    page_id: str,
    post_id: str,
    message: str,
    comment_id: str | None = None,
) -> dict[str, Any]:
    """Module-level wrapper enforcing make_post_object_id on post comments."""
    return _default_client().post_facebook_comment(page_id, post_id, message, comment_id=comment_id)


def publish_facebook_reel(page_id: str, video_url: str, description: str) -> dict[str, Any]:
    """Module-level wrapper for Reel publishing."""
    return _default_client().publish_facebook_reel(page_id, video_url, description)


def publish_facebook_photo(page_id: str, image_url: str, caption: str) -> dict[str, Any]:
    """Module-level wrapper for Photo Post publishing."""
    return _default_client().publish_facebook_photo(page_id, image_url, caption)


def update_facebook_page_info(
    page_id: str,
    website: str | None = None,
    emails: list[str] | None = None,
    about: str | None = None,
) -> dict[str, Any]:
    """Module-level wrapper for updating Page info after warmup."""
    return _default_client().update_facebook_page_info(page_id, website=website, emails=emails, about=about)


def publish_pinterest_pin(
    board_id: str,
    title: str,
    description: str,
    link: str,
    image_url: str | None = None,
    image_base64: str | None = None,
) -> dict[str, Any]:
    """Module-level wrapper for Pinterest Pin creation."""
    return _default_client().publish_pinterest_pin(
        board_id=board_id,
        title=title,
        description=description,
        link=link,
        image_url=image_url,
        image_base64=image_base64,
    )
