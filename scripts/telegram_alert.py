"""
telegram_alert.py — Safe Telegram Bot API notification helper.
Never crashes pipelines if TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID are unset or network fails.
"""

from __future__ import annotations

import os

import requests

try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:
    pass

TELEGRAM_API_TEMPLATE = "https://api.telegram.org/bot{token}/sendMessage"
MAX_MESSAGE_LEN = 4000


def send_telegram_alert(
    message: str,
    parse_mode: str = "HTML",
    silent: bool = False,
    timeout: int = 15,
) -> bool:
    """
    Send a Telegram message via Bot API.
    Returns False safely (without raising) when env vars are missing or request fails.
    """
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("[telegram_alert] TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set; skipping alert.")
        return False

    text = (message or "").strip()
    if not text:
        return False
    if len(text) > MAX_MESSAGE_LEN:
        text = text[: MAX_MESSAGE_LEN - 3] + "..."

    url = TELEGRAM_API_TEMPLATE.format(token=token)
    payload = {
        "chat_id": chat_id,
        "text": text,
        "disable_notification": bool(silent),
        "disable_web_page_preview": True,
    }
    if parse_mode:
        payload["parse_mode"] = parse_mode

    try:
        resp = requests.post(url, json=payload, timeout=timeout)
        if resp.status_code == 200:
            return True
        print(f"[telegram_alert] Warning: Telegram API returned HTTP {resp.status_code}: {resp.text[:200]}")
        return False
    except Exception as exc:
        print(f"[telegram_alert] Warning: failed to deliver alert: {exc}")
        return False


if __name__ == "__main__":
    send_telegram_alert("Studio pipeline Telegram alert check.")
