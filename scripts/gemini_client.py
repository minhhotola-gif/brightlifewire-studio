"""
gemini_client.py — REST client for Google Gemini with multi-key rotation.
Guardrail #1: All JSON calls enforce thinkingConfig={"thinkingBudget": 0}
and maxOutputTokens >= 1024 so thinking models never truncate JSON output.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

import requests

try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:
    pass

DEFAULT_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
GEMINI_ENDPOINT_TEMPLATE = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)
MIN_JSON_OUTPUT_TOKENS = 1024
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class GeminiClientError(RuntimeError):
    """Raised when all rotated Gemini API keys fail."""


def get_api_keys() -> list[str]:
    """Collect deduplicated Gemini API keys from GEMINI_API_KEYS, GEMINI_API_KEY_4, GEMINI_API_KEY_5."""
    raw_pool = os.getenv("GEMINI_API_KEYS", "")
    candidates = [item.strip() for item in re.split(r"[,;\s]+", raw_pool) if item.strip()]
    for extra_var in ("GEMINI_API_KEY_4", "GEMINI_API_KEY_5", "GEMINI_API_KEY"):
        val = os.getenv(extra_var, "").strip()
        if val:
            candidates.append(val)

    seen: set[str] = set()
    ordered: list[str] = []
    for key in candidates:
        if key not in seen:
            seen.add(key)
            ordered.append(key)
    return ordered


def _extract_candidate_text(payload: dict[str, Any]) -> str:
    """Extract concatenated text parts from a Gemini generateContent response."""
    candidates = payload.get("candidates") or []
    if not candidates:
        raise GeminiClientError(f"Gemini returned no candidates: {payload}")
    parts = candidates[0].get("content", {}).get("parts", [])
    chunks = [part.get("text", "") for part in parts if isinstance(part, dict) and part.get("text")]
    text = "".join(chunks).strip()
    if not text:
        raise GeminiClientError(f"Gemini returned empty text parts: {payload}")
    return text


def _strip_code_fences(raw_text: str) -> str:
    """Strip markdown ```json fences around model output if present."""
    cleaned = raw_text.strip()
    fence_match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if fence_match:
        return fence_match.group(1).strip()
    return cleaned


def _parse_json_response(raw_text: str) -> dict[str, Any] | list[Any]:
    """Parse JSON safely from Gemini text, recovering embedded object/array if needed."""
    cleaned = _strip_code_fences(raw_text)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        for opener, closer in (("{", "}"), ("[", "]")):
            start = cleaned.find(opener)
            end = cleaned.rfind(closer)
            if start != -1 and end > start:
                try:
                    return json.loads(cleaned[start : end + 1])
                except json.JSONDecodeError:
                    continue
        raise


def _request_generate_content(
    prompt: str,
    *,
    system_instruction: str | None = None,
    model: str | None = None,
    generation_config: dict[str, Any] | None = None,
    timeout: int = 45,
) -> dict[str, Any]:
    """Call Gemini REST endpoint while rotating across available API keys."""
    keys = get_api_keys()
    if not keys:
        raise GeminiClientError(
            "No Gemini API keys configured (expected GEMINI_API_KEYS, GEMINI_API_KEY_4, or GEMINI_API_KEY_5)."
        )

    target_model = (model or DEFAULT_MODEL).strip()
    url = GEMINI_ENDPOINT_TEMPLATE.format(model=target_model)

    body: dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": generation_config or {},
    }
    if system_instruction:
        body["systemInstruction"] = {"parts": [{"text": system_instruction}]}

    last_error = ""
    for idx, api_key in enumerate(keys):
        try:
            resp = requests.post(
                url,
                params={"key": api_key},
                headers={"Content-Type": "application/json"},
                json=body,
                timeout=timeout,
            )
            if resp.status_code == 200:
                return resp.json()

            last_error = f"HTTP {resp.status_code}: {resp.text[:300]}"
            if resp.status_code in RETRYABLE_STATUS_CODES:
                time.sleep(min(2.0 * (idx + 1), 6.0))
                continue
            # Non-retryable client error (e.g. bad payload), fail immediately unless key-specific
            if resp.status_code in {401, 403}:
                continue
            raise GeminiClientError(last_error)
        except requests.RequestException as exc:
            last_error = str(exc)
            time.sleep(min(1.5 * (idx + 1), 5.0))

    raise GeminiClientError(f"All {len(keys)} Gemini API key(s) failed. Last error: {last_error}")


def generate_text(
    prompt: str,
    *,
    system_instruction: str | None = None,
    model: str | None = None,
    temperature: float = 0.7,
    max_output_tokens: int = 1024,
) -> str:
    """Generate plain text from Gemini with thinkingBudget=0 for fast deterministic output."""
    gen_config = {
        "temperature": temperature,
        "maxOutputTokens": max(256, int(max_output_tokens)),
        "thinkingConfig": {"thinkingBudget": 0},
    }
    payload = _request_generate_content(
        prompt,
        system_instruction=system_instruction,
        model=model,
        generation_config=gen_config,
    )
    return _extract_candidate_text(payload)


def generate_json(
    prompt: str,
    *,
    system_instruction: str | None = None,
    model: str | None = None,
    temperature: float = 0.3,
    max_output_tokens: int = 2048,
) -> dict[str, Any] | list[Any]:
    """
    Generate structured JSON from Gemini.
    Enforces Guardrail #1: thinkingConfig={"thinkingBudget": 0} and maxOutputTokens >= 1024.
    """
    gen_config = {
        "temperature": temperature,
        "maxOutputTokens": max(MIN_JSON_OUTPUT_TOKENS, int(max_output_tokens)),
        "responseMimeType": "application/json",
        "thinkingConfig": {"thinkingBudget": 0},
    }
    payload = _request_generate_content(
        prompt,
        system_instruction=system_instruction,
        model=model,
        generation_config=gen_config,
    )
    raw_text = _extract_candidate_text(payload)
    return _parse_json_response(raw_text)


if __name__ == "__main__":
    print(f"[gemini_client] Configured keys: {len(get_api_keys())}, default model: {DEFAULT_MODEL}")
