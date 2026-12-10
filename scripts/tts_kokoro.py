"""
tts_kokoro.py — Synthesize crisp native-accent narration WAV audio using Kokoro-ONNX.
Returns (wav_path, duration_sec).
"""

from __future__ import annotations

import os
import re
import tempfile
import wave
from pathlib import Path

import numpy as np
import requests

KOKORO_MODEL_URL = os.getenv(
    "KOKORO_MODEL_URL",
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx",
)
KOKORO_VOICES_URL = os.getenv(
    "KOKORO_VOICES_URL",
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
)
DEFAULT_MODEL_DIR = Path(os.getenv("KOKORO_MODEL_DIR", Path.home() / ".cache" / "kokoro_onnx"))
DEFAULT_VOICE = "af_bella"


def _download_if_missing(url: str, target_path: Path) -> Path:
    """Download a Kokoro ONNX model asset into local cache if not already present."""
    if target_path.exists() and target_path.stat().st_size > 1024:
        return target_path
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_suffix(target_path.suffix + ".part")
    with requests.get(url, stream=True, timeout=180) as resp:
        resp.raise_for_status()
        with tmp_path.open("wb") as handle:
            for chunk in resp.iter_content(chunk_size=1024 * 256):
                if chunk:
                    handle.write(chunk)
    tmp_path.replace(target_path)
    return target_path


def ensure_kokoro_models(model_dir: Path | None = None) -> tuple[Path, Path]:
    """Ensure kokoro-v1.0.onnx and voices-v1.0.bin exist locally."""
    base_dir = model_dir or DEFAULT_MODEL_DIR
    model_path = _download_if_missing(KOKORO_MODEL_URL, base_dir / "kokoro-v1.0.onnx")
    voices_path = _download_if_missing(KOKORO_VOICES_URL, base_dir / "voices-v1.0.bin")
    return model_path, voices_path


def clean_narration_text(text: str) -> str:
    """Strip URLs, markdown artifacts, and extra whitespace for natural TTS cadence."""
    cleaned = re.sub(r"https?://\S+", "", text or "")
    cleaned = re.sub(r"[#*_`~>|]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _write_wav_pcm16(samples: np.ndarray, sample_rate: int, out_path: Path) -> float:
    """Write float32 audio samples [-1.0, 1.0] to a mono 16-bit PCM WAV file."""
    arr = np.asarray(samples, dtype=np.float32).flatten()
    if arr.size == 0:
        raise ValueError("Kokoro synthesized 0 audio samples.")
    arr = np.clip(arr, -1.0, 1.0)
    pcm16 = (arr * 32767.0).astype(np.int16)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(pcm16.tobytes())

    duration_sec = float(arr.size) / float(sample_rate)
    return round(duration_sec, 3)


def synthesize_speech(
    text: str,
    voice: str = DEFAULT_VOICE,
    output_path: str | Path | None = None,
    speed: float = 1.02,
    lang: str = "en-us",
) -> tuple[str, float]:
    """
    Synthesize speech using Kokoro-ONNX and save to WAV.
    Returns (wav_path, duration_sec).
    """
    from kokoro_onnx import Kokoro

    narration = clean_narration_text(text)
    if not narration:
        raise ValueError("Narration text is empty after cleaning.")

    model_path, voices_path = ensure_kokoro_models()
    kokoro = Kokoro(str(model_path), str(voices_path))
    samples, sample_rate = kokoro.create(narration, voice=voice or DEFAULT_VOICE, speed=speed, lang=lang)

    if output_path is None:
        fd, tmp_name = tempfile.mkstemp(prefix="kokoro_", suffix=".wav")
        os.close(fd)
        target = Path(tmp_name)
    else:
        target = Path(output_path)

    duration_sec = _write_wav_pcm16(samples, sample_rate, target)
    return str(target), duration_sec


def main() -> None:
    """CLI smoke check for Kokoro-ONNX configuration."""
    print(f"[tts_kokoro] Ready (cache_dir={DEFAULT_MODEL_DIR}, default_voice={DEFAULT_VOICE}).")


if __name__ == "__main__":
    main()
