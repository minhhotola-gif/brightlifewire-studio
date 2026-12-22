"""
gemini_client.py — REST client for Google Gemini with multi-key rotation.
Guardrail #1: All calls use the lowest thinking setting the model accepts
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

FALLBACK_MODELS = "gemini-3.5-flash-lite,gemini-3.1-flash-lite"
MODELS = [m.strip() for m in (os.getenv("GEMINI_MODEL", "").strip() or FALLBACK_MODELS).split(",") if m.strip()]
DEFAULT_MODEL = MODELS[0]
GEMINI_ENDPOINT_TEMPLATE = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)
MIN_JSON_OUTPUT_TOKENS = 1024
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


def _thinking_config(model: str) -> dict[str, Any]:
    """Lowest thinking setting each model family accepts (Gemini 3+ rejects thinkingBudget=0)."""
    if model.startswith("gemini-2."):
        return {"thinkingBudget": 0}
    return {"thinkingLevel": "minimal" if "lite" in model else "low"}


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

    last_error = ""
    for target_model in [model] if model else MODELS:
        config = {**(generation_config or {}), "thinkingConfig": _thinking_config(target_model)}
        body: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": config,
        }
        if system_instruction:
            body["systemInstruction"] = {"parts": [{"text": system_instruction}]}

        idx = 0
        while idx < len(keys):
            try:
                resp = requests.post(
                    GEMINI_ENDPOINT_TEMPLATE.format(model=target_model),
                    # Header, not query string: request errors print the URL into public Actions logs.
                    headers={"Content-Type": "application/json", "x-goog-api-key": keys[idx]},
                    json=body,
                    timeout=timeout,
                )
            except requests.RequestException as exc:
                last_error = f"{target_model}: {type(exc).__name__}"
                idx += 1
                time.sleep(min(1.5 * idx, 5.0))
                continue

            if resp.status_code == 200:
                return resp.json()

            last_error = f"{target_model}: HTTP {resp.status_code} {resp.text[:300]}"
            print(f"[gemini_client] {last_error}")
            if resp.status_code == 400 and "thinkingConfig" in config:
                # Thinking options change between model versions; retry once without them.
                del config["thinkingConfig"]
                continue
            if resp.status_code in RETRYABLE_STATUS_CODES or resp.status_code in (400, 401, 403):
                idx += 1
                time.sleep(min(2.0 * idx, 6.0))
                continue
            break  # e.g. 404: this model is gone, move on to the next one

    raise GeminiClientError(f"All {len(keys)} Gemini API key(s) failed. Last error: {last_error}")


def generate_text(
    prompt: str,
    *,
    system_instruction: str | None = None,
    model: str | None = None,
    temperature: float = 0.7,
    max_output_tokens: int = 1024,
) -> str:
    """Generate plain text from Gemini with minimal thinking for fast deterministic output."""
    gen_config = {
        "temperature": temperature,
        "maxOutputTokens": max(256, int(max_output_tokens)),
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
    Enforces Guardrail #1: minimal thinking and maxOutputTokens >= 1024.
    """
    gen_config = {
        "temperature": temperature,
        "maxOutputTokens": max(MIN_JSON_OUTPUT_TOKENS, int(max_output_tokens)),
        "responseMimeType": "application/json",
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
