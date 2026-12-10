"""
update_web_health.py — Probe live site (index.html, sitemap.xml, news-sitemap.xml,
feed.xml, robots.txt, data/news.json), measure TTFB, check max-image-preview:large,
write raw status diagnostics to data/web_health.json, and send Telegram alert on
critical failures.
Guardrail #4: Always inspect & record raw status (including GA4 error_fallback).
"""

from __future__ import annotations

import os
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from fetch_ga4_metrics import GA4_METRICS_PATH
from studio_common import DATA_DIR, get_site_url, load_json, save_json
from telegram_alert import send_telegram_alert

WEB_HEALTH_PATH = DATA_DIR / "web_health.json"
CRITICAL_TTFB_MS = 3000.0
ENDPOINTS = (
    "index.html",
    "sitemap.xml",
    "news-sitemap.xml",
    "feed.xml",
    "robots.txt",
    "data/news.json",
)


def _probe_endpoint(site_url: str, path: str) -> dict[str, Any]:
    """Fetch an endpoint, measure TTFB in milliseconds, and validate content."""
    url = f"{site_url.rstrip('/')}/{path.lstrip('/')}"
    try:
        resp = requests.get(
            url,
            timeout=20,
            headers={"User-Agent": "MWN-Health-Probe/2.0"},
        )
        ttfb_ms = round(resp.elapsed.total_seconds() * 1000.0, 1)
        body = resp.text or ""
        ok = resp.status_code == 200
        detail = None if ok else f"HTTP {resp.status_code}"

        extra: dict[str, Any] = {}
        if ok and path == "index.html":
            has_max_preview = "max-image-preview:large" in body.lower()
            extra["max_image_preview_large"] = has_max_preview
            if not has_max_preview:
                ok = False
                detail = "Missing meta directive max-image-preview:large"

        elif ok and path == "robots.txt":
            has_disallow_dash = "disallow: /dashboard.html" in body.lower()
            extra["disallow_dashboard"] = has_disallow_dash
            if not has_disallow_dash:
                detail = "Missing Disallow: /dashboard.html"

        elif ok and path.endswith(".xml"):
            try:
                ET.fromstring(body)
                extra["valid_xml"] = True
            except ET.ParseError as exc:
                ok = False
                extra["valid_xml"] = False
                detail = f"Invalid XML: {exc}"

        elif ok and path == "data/news.json":
            try:
                parsed = resp.json()
                is_list = isinstance(parsed, list)
                extra["valid_json"] = is_list
                extra["article_count"] = len(parsed) if is_list else 0
                if not is_list:
                    ok = False
                    detail = "news.json did not return a JSON array"
            except ValueError as exc:
                ok = False
                extra["valid_json"] = False
                detail = f"Invalid JSON: {exc}"

        if ok and ttfb_ms > CRITICAL_TTFB_MS:
            detail = f"Slow TTFB ({ttfb_ms} ms > {CRITICAL_TTFB_MS} ms)"

        return {
            "url": url,
            "ok": ok,
            "status_code": resp.status_code,
            "ttfb_ms": ttfb_ms,
            "detail": detail,
            **extra,
        }
    except Exception as exc:
        return {
            "url": url,
            "ok": False,
            "status_code": None,
            "ttfb_ms": None,
            "detail": str(exc)[:300],
        }


def _probe_goatcounter() -> dict[str, Any]:
    site = os.getenv("GOATCOUNTER_SITE", "").strip()
    token = os.getenv("GOATCOUNTER_TOKEN", "").strip()
    if not site or not token:
        return {"status": "not_configured", "error_detail": "GOATCOUNTER_SITE or GOATCOUNTER_TOKEN unset"}
    try:
        resp = requests.get(
            f"https://{site}.goatcounter.com/api/v0/me",
            headers={"Authorization": f"Bearer {token}"},
            timeout=15,
        )
        if resp.status_code == 200:
            return {"status": "ok", "error_detail": None}
        return {"status": "error_fallback", "error_detail": f"HTTP {resp.status_code}"}
    except Exception as exc:
        return {"status": "error_fallback", "error_detail": str(exc)[:200]}


def run_web_health_check() -> dict[str, Any]:
    """Run all site probes, check SEO + GA4 raw status, persist data/web_health.json."""
    site_url = get_site_url()
    checked_at = datetime.now(timezone.utc).isoformat()

    probe_results: dict[str, Any] = {}
    critical_failures: list[str] = []

    for endpoint in ENDPOINTS:
        res = _probe_endpoint(site_url, endpoint)
        probe_results[endpoint] = res
        if not res["ok"]:
            critical_failures.append(f"{endpoint}: {res.get('detail')}")

    ga4_raw = load_json(
        GA4_METRICS_PATH,
        default={"status": "not_configured", "error_detail": "ga4_metrics.json not generated yet"},
    )
    goatcounter_raw = _probe_goatcounter()

    index_res = probe_results.get("index.html", {})
    seo_status = {
        "status": "ok" if index_res.get("ok") and index_res.get("max_image_preview_large") else "error",
        "max_image_preview_large": bool(index_res.get("max_image_preview_large")),
        "ttfb_ms": index_res.get("ttfb_ms"),
    }

    overall_status = "ok" if not critical_failures else "critical_failure"
    health_payload = {
        "status": overall_status,
        "checked_at": checked_at,
        "site_url": site_url,
        "critical_failures": critical_failures,
        "endpoints": probe_results,
        "seo": seo_status,
        "ga4": {
            "status": ga4_raw.get("status", "not_configured"),
            "error_detail": ga4_raw.get("error_detail"),
        },
        "goatcounter": goatcounter_raw,
    }
    save_json(WEB_HEALTH_PATH, health_payload)
    print(f"[update_web_health] status={overall_status}, failures={len(critical_failures)}")

    if critical_failures:
        alert_lines = "\n".join(f"• {f}" for f in critical_failures[:8])
        send_telegram_alert(f"<b>CRITICAL Web Health Failure ({site_url})</b>\n{alert_lines}")

    return health_payload


def main() -> None:
    """Entry point for 2h web health monitoring."""
    run_web_health_check()


if __name__ == "__main__":
    main()
