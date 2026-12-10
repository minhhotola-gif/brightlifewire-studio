"""
fetch_ga4_metrics.py — Pull reading quality & acquisition metrics from
Google Analytics 4 Data API using GA4_PROPERTY_ID and GA4_SERVICE_ACCOUNT_JSON.
Guardrail #4: Always outputs explicit "status": "ok" or "status": "error_fallback"
with "error_detail" so hidden failures are never masked on the UI.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from studio_common import DATA_DIR, save_json

GA4_METRICS_PATH = DATA_DIR / "ga4_metrics.json"


def _load_service_account_info(raw_value: str) -> dict[str, Any]:
    """Parse GA4_SERVICE_ACCOUNT_JSON from either a JSON string or file path."""
    cleaned = raw_value.strip()
    if cleaned.startswith("{"):
        return json.loads(cleaned)
    path = Path(cleaned)
    if path.exists() and path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    raise ValueError("GA4_SERVICE_ACCOUNT_JSON is neither valid JSON nor an existing file path.")


def fetch_metrics() -> dict[str, Any]:
    """Query GA4 Data API for 7-day totals and channel breakdown; persist data/ga4_metrics.json."""
    checked_at = datetime.now(timezone.utc).isoformat()
    property_id = os.getenv("GA4_PROPERTY_ID", "").strip()
    raw_sa = os.getenv("GA4_SERVICE_ACCOUNT_JSON", "").strip()

    if not property_id or not raw_sa:
        payload: dict[str, Any] = {
            "status": "error_fallback",
            "checked_at": checked_at,
            "property_id": property_id or None,
            "error_detail": "GA4_PROPERTY_ID or GA4_SERVICE_ACCOUNT_JSON is not configured.",
            "totals": {},
            "channels": [],
        }
        save_json(GA4_METRICS_PATH, payload)
        print(f"[fetch_ga4_metrics] error_fallback: {payload['error_detail']}")
        return payload

    try:
        from google.analytics.data_v1beta import BetaAnalyticsDataClient
        from google.analytics.data_v1beta.types import DateRange, Dimension, Metric, RunReportRequest
        from google.oauth2 import service_account

        sa_info = _load_service_account_info(raw_sa)
        credentials = service_account.Credentials.from_service_account_info(
            sa_info,
            scopes=["https://www.googleapis.com/auth/analytics.readonly"],
        )
        client = BetaAnalyticsDataClient(credentials=credentials)
        prop_name = property_id if property_id.startswith("properties/") else f"properties/{property_id}"

        totals_req = RunReportRequest(
            property=prop_name,
            date_ranges=[DateRange(start_date="7daysAgo", end_date="today")],
            metrics=[
                Metric(name="sessions"),
                Metric(name="activeUsers"),
                Metric(name="screenPageViews"),
                Metric(name="engagedSessions"),
                Metric(name="averageSessionDuration"),
            ],
        )
        totals_resp = client.run_report(totals_req)

        totals: dict[str, float | int] = {
            "sessions": 0,
            "activeUsers": 0,
            "screenPageViews": 0,
            "engagedSessions": 0,
            "averageSessionDuration": 0.0,
        }
        if totals_resp.rows:
            vals = totals_resp.rows[0].metric_values
            totals = {
                "sessions": int(float(vals[0].value or 0)),
                "activeUsers": int(float(vals[1].value or 0)),
                "screenPageViews": int(float(vals[2].value or 0)),
                "engagedSessions": int(float(vals[3].value or 0)),
                "averageSessionDuration": round(float(vals[4].value or 0.0), 2),
            }

        channels_req = RunReportRequest(
            property=prop_name,
            date_ranges=[DateRange(start_date="7daysAgo", end_date="today")],
            dimensions=[Dimension(name="sessionDefaultChannelGroup"), Dimension(name="sessionSource")],
            metrics=[Metric(name="sessions"), Metric(name="screenPageViews")],
            limit=25,
        )
        channels_resp = client.run_report(channels_req)
        channels: list[dict[str, Any]] = []
        for row in channels_resp.rows:
            channels.append(
                {
                    "channel_group": row.dimension_values[0].value,
                    "source": row.dimension_values[1].value,
                    "sessions": int(float(row.metric_values[0].value or 0)),
                    "page_views": int(float(row.metric_values[1].value or 0)),
                }
            )

        payload = {
            "status": "ok",
            "checked_at": checked_at,
            "property_id": property_id,
            "error_detail": None,
            "window": "last_7_days",
            "totals": totals,
            "channels": channels,
        }
        save_json(GA4_METRICS_PATH, payload)
        print(f"[fetch_ga4_metrics] ok: sessions={totals['sessions']}, views={totals['screenPageViews']}")
        return payload
    except Exception as exc:
        payload = {
            "status": "error_fallback",
            "checked_at": checked_at,
            "property_id": property_id,
            "error_detail": str(exc)[:400],
            "totals": {},
            "channels": [],
        }
        save_json(GA4_METRICS_PATH, payload)
        print(f"[fetch_ga4_metrics] error_fallback: {payload['error_detail']}")
        return payload


def main() -> None:
    """Entry point for GA4 Data API metrics collection."""
    fetch_metrics()


if __name__ == "__main__":
    main()
