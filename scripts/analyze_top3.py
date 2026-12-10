"""
analyze_top3.py — Self-learning loop (runs every 2 days) scoring per-channel
retention & engagement metrics and writing winning configurations to data/winning_strategy.json.
"""

from __future__ import annotations

import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from composio_client import ComposioClient
from studio_common import DATA_DIR, is_placeholder_id, load_channels_config, load_json, save_json
from telegram_alert import send_telegram_alert

STRATEGY_PATH = DATA_DIR / "winning_strategy.json"
POSTED_REELS_PATH = DATA_DIR / "posted_reels.json"


def _extract_metric_value(insights_payload: dict[str, Any], metric_name: str) -> float:
    """Extract numeric metric total from a Facebook insights response dict."""
    entries = insights_payload.get("data") if isinstance(insights_payload, dict) else None
    if not isinstance(entries, list):
        return 0.0
    for item in entries:
        if isinstance(item, dict) and item.get("name") == metric_name:
            values = item.get("values") or []
            total = 0.0
            for val in values:
                if isinstance(val, dict) and isinstance(val.get("value"), (int, float)):
                    total += float(val["value"])
            return total
    return 0.0


def analyze_and_update_strategy() -> dict[str, Any]:
    """Score channels by retention + engagement and persist top-3 winning strategy."""
    cfg = load_channels_config()
    channels = [c for c in cfg.get("reels_channels", []) if isinstance(c, dict)]
    posted_reels = load_json(POSTED_REELS_PATH, default=[])
    if not isinstance(posted_reels, list):
        posted_reels = []

    composio = ComposioClient()
    live_insights: dict[str, dict[str, float]] = {}

    if composio.is_configured():
        for ch in channels:
            pid = str(ch.get("page_id") or "").strip()
            code = str(ch.get("code") or "")
            if is_placeholder_id(pid):
                continue
            try:
                raw = composio.get_page_insights(pid)
                views = _extract_metric_value(raw, "page_video_views")
                impressions = _extract_metric_value(raw, "page_impressions")
                engagements = _extract_metric_value(raw, "page_post_engagements")
                retention_proxy = (views / impressions) if impressions > 0 else 0.0
                engagement_rate = (engagements / impressions) if impressions > 0 else 0.0
                live_insights[code] = {
                    "views": views,
                    "impressions": impressions,
                    "engagements": engagements,
                    "retention_score": round(retention_proxy * 100.0, 2),
                    "engagement_rate": round(engagement_rate * 100.0, 2),
                }
            except Exception as exc:
                print(f"[analyze_top3] Warning fetching insights for {code}: {exc}")

    # Aggregate historical layout/voice performance per channel
    layout_counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    voice_counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    post_counts: dict[str, int] = defaultdict(int)

    for rec in posted_reels:
        if not isinstance(rec, dict):
            continue
        code = str(rec.get("channel_code") or "")
        if not code:
            continue
        post_counts[code] += 1
        if rec.get("layout"):
            layout_counts[code][str(rec["layout"])] += 1
        if rec.get("voice"):
            voice_counts[code][str(rec["voice"])] += 1

    channel_scores: list[dict[str, Any]] = []
    per_channel_best: dict[str, dict[str, Any]] = {}

    for ch in channels:
        code = str(ch.get("code") or "")
        metrics = live_insights.get(code, {})
        retention = float(metrics.get("retention_score", 0.0))
        engagement = float(metrics.get("engagement_rate", 0.0))
        volume_bonus = min(post_counts[code], 20) * 0.5
        composite_score = round((retention * 0.7) + (engagement * 0.3) + volume_bonus, 3)

        best_layout = (
            max(layout_counts[code], key=layout_counts[code].get)
            if layout_counts[code]
            else str(ch.get("theme") or "dark_navy")
        )
        best_voice = (
            max(voice_counts[code], key=voice_counts[code].get)
            if voice_counts[code]
            else str(ch.get("voice") or "af_bella")
        )

        entry = {
            "channel_code": code,
            "name": ch.get("name"),
            "score": composite_score,
            "retention_score": retention,
            "engagement_rate": engagement,
            "posts_tracked": post_counts[code],
            "layout": best_layout,
            "voice": best_voice,
        }
        channel_scores.append(entry)
        per_channel_best[code] = {
            "layout": best_layout,
            "voice": best_voice,
            "score": composite_score,
        }

    channel_scores.sort(key=lambda item: item["score"], reverse=True)
    top3 = channel_scores[:3]
    winning_layouts = list(dict.fromkeys(item["layout"] for item in top3 if item.get("layout")))

    strategy = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "status": "ok",
        "top3_channels": top3,
        "winning_layouts": winning_layouts or ["dark_navy", "tech_cyber", "tactical_dark"],
        "per_channel_best": per_channel_best,
    }
    save_json(STRATEGY_PATH, strategy)
    print(f"[analyze_top3] Updated winning_strategy.json (top3={[c['channel_code'] for c in top3]}).")

    if top3 and top3[0]["score"] > 0:
        summary = ", ".join(f"{c['channel_code']} ({c['score']})" for c in top3)
        send_telegram_alert(f"<b>Top 3 Reels Channels (2-Day Review)</b>\n{summary}", silent=True)

    return strategy


def main() -> None:
    """Entry point for 2-day retention optimization loop."""
    analyze_and_update_strategy()


if __name__ == "__main__":
    main()
