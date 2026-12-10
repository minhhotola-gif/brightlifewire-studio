"""
update_dashboard.py — Aggregate Fanpage stats, GoatCounter realtime traffic,
and GA4 metrics into data/dashboard_metrics.json.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from composio_client import ComposioClient
from fetch_ga4_metrics import GA4_METRICS_PATH, fetch_metrics as fetch_ga4
from studio_common import DATA_DIR, is_placeholder_id, load_channels_config, load_json, save_json

DASHBOARD_PATH = DATA_DIR / "dashboard_metrics.json"


def _fetch_goatcounter_stats() -> dict[str, Any]:
    """Query GoatCounter API v0 for 7-day site hit totals."""
    site = os.getenv("GOATCOUNTER_SITE", "").strip()
    token = os.getenv("GOATCOUNTER_TOKEN", "").strip()
    if not site or not token:
        return {
            "status": "error_fallback",
            "error_detail": "GOATCOUNTER_SITE or GOATCOUNTER_TOKEN is not configured.",
            "total_hits_7d": 0,
        }

    end_dt = datetime.now(timezone.utc).date()
    start_dt = end_dt - timedelta(days=7)
    url = f"https://{site}.goatcounter.com/api/v0/stats/total"
    try:
        resp = requests.get(
            url,
            headers={"Authorization": f"Bearer {token}"},
            params={"start": start_dt.isoformat(), "end": end_dt.isoformat()},
            timeout=20,
        )
        if resp.status_code != 200:
            return {
                "status": "error_fallback",
                "error_detail": f"GoatCounter HTTP {resp.status_code}: {resp.text[:200]}",
                "total_hits_7d": 0,
            }
        data = resp.json()
        return {
            "status": "ok",
            "error_detail": None,
            "site": site,
            "total_hits_7d": int(data.get("total", 0)),
            "total_events_7d": int(data.get("total_events", 0)),
        }
    except Exception as exc:
        return {
            "status": "error_fallback",
            "error_detail": str(exc)[:300],
            "total_hits_7d": 0,
        }


def _fetch_fanpage_stats(cfg: dict[str, Any]) -> dict[str, Any]:
    """Fetch managed Fanpage inventory & insights via Composio."""
    composio = ComposioClient()
    if not composio.is_configured():
        return {
            "status": "error_fallback",
            "error_detail": "COMPOSIO_API_KEY is not configured.",
            "managed_pages_count": 0,
            "pages": [],
        }

    try:
        managed = composio.list_managed_pages()
        by_id = {str(p.get("id") or p.get("page_id") or ""): p for p in managed}
        channels = list(cfg.get("reels_channels") or [])
        if isinstance(cfg.get("photo_dispatch_channel"), dict):
            channels.append(cfg["photo_dispatch_channel"])

        summaries: list[dict[str, Any]] = []
        for ch in channels:
            if not isinstance(ch, dict):
                continue
            pid = str(ch.get("page_id") or "").strip()
            if is_placeholder_id(pid):
                continue
            page_meta = by_id.get(pid, {})
            insights_status = "ok"
            insights_raw: dict[str, Any] = {}
            try:
                insights_raw = composio.get_page_insights(pid)
            except Exception as exc:
                insights_status = f"error: {exc}"
            summaries.append(
                {
                    "code": ch.get("code"),
                    "page_id": pid,
                    "name": page_meta.get("name") or ch.get("name"),
                    "insights_status": insights_status,
                    "insights": insights_raw.get("data", []),
                }
            )

        return {
            "status": "ok",
            "error_detail": None,
            "managed_pages_count": len(managed),
            "pages": summaries,
        }
    except Exception as exc:
        return {
            "status": "error_fallback",
            "error_detail": str(exc)[:300],
            "managed_pages_count": 0,
            "pages": [],
        }


def update_dashboard() -> dict[str, Any]:
    """Aggregate GA4, GoatCounter, and Fanpage stats into data/dashboard_metrics.json."""
    cfg = load_channels_config()
    ga4_data = load_json(GA4_METRICS_PATH, default=None)
    if not isinstance(ga4_data, dict) or ga4_data.get("status") == "not_initialized":
        ga4_data = fetch_ga4()

    goatcounter_data = _fetch_goatcounter_stats()
    fanpages_data = _fetch_fanpage_stats(cfg)

    posted_reels = load_json(DATA_DIR / "posted_reels.json", default=[])
    bluesky_hashes = load_json(DATA_DIR / "posted_bluesky_hashes.json", default=[])
    pinterest_hashes = load_json(DATA_DIR / "posted_pinterest_hashes.json", default=[])

    dashboard = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "ga4": ga4_data,
        "goatcounter": goatcounter_data,
        "fanpages": fanpages_data,
        "studio_counts": {
            "reels_published": len(posted_reels) if isinstance(posted_reels, list) else 0,
            "bluesky_published": len(bluesky_hashes) if isinstance(bluesky_hashes, list) else 0,
            "pinterest_published": len(pinterest_hashes) if isinstance(pinterest_hashes, list) else 0,
        },
    }
    save_json(DASHBOARD_PATH, dashboard)
    print(
        f"[update_dashboard] Updated dashboard_metrics.json "
        f"(ga4={ga4_data.get('status')}, goatcounter={goatcounter_data.get('status')}, "
        f"fanpages={fanpages_data.get('status')})."
    )
    return dashboard


def main() -> None:
    """Entry point for 3x daily dashboard aggregation."""
    update_dashboard()


if __name__ == "__main__":
    main()
