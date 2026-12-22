"""
studio_common.py — Shared path, configuration, JSON I/O, and news feed helpers
for studio-repo scripts.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import requests

try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:
    pass

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / "config" / "channels.json"
DATA_DIR = REPO_ROOT / "data"

DEFAULT_SITE_URL = "https://your-domain.com"
HTTP_TIMEOUT = 25


def load_json(path: Path, default: Any = None) -> Any:
    """Read JSON from disk, returning default if missing or invalid."""
    if not path.exists():
        return default
    try:
        text = path.read_text(encoding="utf-8").strip()
        if not text:
            return default
        return json.loads(text)
    except (OSError, json.JSONDecodeError):
        return default


def save_json(path: Path, payload: Any) -> None:
    """Persist JSON cleanly with UTF-8 encoding and 2-space indentation."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_channels_config() -> dict[str, Any]:
    """Load config/channels.json."""
    cfg = load_json(CONFIG_PATH, default={})
    return cfg if isinstance(cfg, dict) else {}


def get_site_url(cfg: dict[str, Any] | None = None) -> str:
    """Resolve WEB_SITE_URL from env or config/channels.json without trailing slash."""
    env_url = os.getenv("WEB_SITE_URL", "").strip()
    if env_url:
        return env_url.rstrip("/")
    loaded = cfg if cfg is not None else load_channels_config()
    cfg_url = str(loaded.get("site_url", "")).strip()
    return (cfg_url or DEFAULT_SITE_URL).rstrip("/")


def is_placeholder_id(value: str | None) -> bool:
    """Return True if a page/board ID is unset or still a template placeholder."""
    val = (value or "").strip()
    return not val or val.upper().startswith("REPLACE_") or val == "YYYY-MM-DD"


def resolve_absolute_url(site_url: str, maybe_relative: str) -> str:
    """Join a relative path with site_url; pass through full http(s) URLs."""
    raw = (maybe_relative or "").strip()
    if not raw:
        return ""
    if raw.startswith("http://") or raw.startswith("https://"):
        return raw
    return f"{site_url.rstrip('/')}/{raw.lstrip('/')}"


def append_utm(url: str, source: str, medium: str, campaign: str) -> str:
    """Append UTM query parameters safely to an article URL."""
    base = (url or "").strip()
    if not base:
        return ""
    sep = "&" if "?" in base else "?"
    clean_campaign = re.sub(r"[^a-zA-Z0-9_-]+", "_", campaign).strip("_") or "studio"
    return f"{base}{sep}utm_source={source}&utm_medium={medium}&utm_campaign={clean_campaign}"


def fetch_news_feed(site_url: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    """
    Fetch WEB_SITE_URL/data/news.json with expected schema:
    [{"slug","title","summary","url","category","image","published_at","source_name"}]
    """
    base = (site_url or get_site_url()).rstrip("/")
    feed_url = f"{base}/data/news.json"
    try:
        resp = requests.get(
            feed_url,
            timeout=HTTP_TIMEOUT,
            headers={"User-Agent": "MWN-Studio-Bot/2.0"},
        )
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, list):
            return []
        valid: list[dict[str, Any]] = []
        for item in data[:limit]:
            if isinstance(item, dict) and item.get("title") and item.get("url"):
                normalized = dict(item)
                normalized["url"] = resolve_absolute_url(base, str(item["url"]))
                if item.get("image"):
                    normalized["image"] = resolve_absolute_url(base, str(item["image"]))
                valid.append(normalized)
        # Evergreen guides first: they are the pages that can rank and earn, news briefs cannot.
        valid.sort(key=lambda a: a.get("article_type") != "evergreen_seo")
        return valid
    except Exception as exc:
        print(f"[studio_common] Warning: failed to fetch {feed_url}: {exc}")
        return []
