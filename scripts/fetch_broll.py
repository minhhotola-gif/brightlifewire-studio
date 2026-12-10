"""
fetch_broll.py — Fetch 3 clean vertical/adaptable B-roll video clips per Reel
from Pexels Videos API and Pixabay Videos API into a temp directory.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

import requests

try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:
    pass

CLIPS_PER_REEL = 3
FALLBACK_QUERIES = [
    "modern city skyline timelapse",
    "digital technology abstract data",
    "financial district architecture",
]
REQUEST_TIMEOUT = 30


def _pick_pexels_mp4(video_obj: dict[str, Any]) -> str | None:
    """Select the cleanest portrait/HD MP4 link from a Pexels video payload."""
    files = video_obj.get("video_files") or []
    mp4s = [f for f in files if isinstance(f, dict) and f.get("file_type") == "video/mp4" and f.get("link")]
    if not mp4s:
        return None
    # Prefer vertical/HD (720 <= width <= 1440) without huge 4K overhead
    mp4s.sort(
        key=lambda f: (
            0 if (f.get("height") or 0) >= (f.get("width") or 0) else 1,
            abs((f.get("width") or 720) - 1080),
        )
    )
    return str(mp4s[0]["link"])


def _search_pexels(query: str, api_key: str, per_page: int = 5) -> list[dict[str, str]]:
    """Query Pexels Videos API for clean stock clips."""
    if not api_key:
        return []
    headers = {"Authorization": api_key, "User-Agent": "MWN-Studio-Bot/2.0"}
    results: list[dict[str, str]] = []
    for orientation in ("portrait", None):
        params: dict[str, Any] = {"query": query, "per_page": per_page}
        if orientation:
            params["orientation"] = orientation
        try:
            resp = requests.get(
                "https://api.pexels.com/videos/search",
                headers=headers,
                params=params,
                timeout=REQUEST_TIMEOUT,
            )
            if resp.status_code != 200:
                continue
            for item in resp.json().get("videos") or []:
                duration = int(item.get("duration") or 0)
                if duration < 3 or duration > 45:
                    continue
                mp4_url = _pick_pexels_mp4(item)
                if mp4_url:
                    results.append({"id": f"pexels_{item.get('id')}", "url": mp4_url})
            if results:
                break
        except Exception:
            continue
    return results


def _search_pixabay(query: str, api_key: str, per_page: int = 5) -> list[dict[str, str]]:
    """Query Pixabay Videos API for clean stock clips."""
    if not api_key:
        return []
    results: list[dict[str, str]] = []
    try:
        resp = requests.get(
            "https://pixabay.com/api/videos/",
            params={
                "key": api_key,
                "q": query,
                "per_page": per_page,
                "safesearch": "true",
                "video_type": "film",
            },
            timeout=REQUEST_TIMEOUT,
        )
        if resp.status_code != 200:
            return []
        for hit in resp.json().get("hits") or []:
            duration = int(hit.get("duration") or 0)
            if duration < 3 or duration > 45:
                continue
            videos = hit.get("videos") or {}
            chosen = videos.get("medium") or videos.get("large") or videos.get("small") or {}
            mp4_url = chosen.get("url")
            if mp4_url:
                results.append({"id": f"pixabay_{hit.get('id')}", "url": str(mp4_url)})
    except Exception:
        return []
    return results


def _download_clip(url: str, target_path: Path) -> bool:
    """Download an MP4 clip to disk and verify non-empty payload."""
    try:
        with requests.get(url, stream=True, timeout=60) as resp:
            resp.raise_for_status()
            with target_path.open("wb") as handle:
                for chunk in resp.iter_content(chunk_size=1024 * 128):
                    if chunk:
                        handle.write(chunk)
        return target_path.exists() and target_path.stat().st_size > 10_000
    except Exception:
        if target_path.exists():
            target_path.unlink(missing_ok=True)
        return False


def fetch_broll_clips(
    queries: list[str],
    output_dir: str | Path | None = None,
    count: int = CLIPS_PER_REEL,
) -> list[str]:
    """
    Query Pexels and Pixabay for `count` (default 3) clean B-roll MP4 clips
    and download them into a temp directory. Returns local MP4 file paths.
    """
    pexels_key = os.getenv("PEXELS_API_KEY", "").strip()
    pixabay_key = os.getenv("PIXABAY_API_KEY", "").strip()
    if not pexels_key and not pixabay_key:
        raise RuntimeError("Neither PEXELS_API_KEY nor PIXABAY_API_KEY is configured.")

    target_dir = Path(output_dir) if output_dir else Path(tempfile.mkdtemp(prefix="mwn_broll_"))
    target_dir.mkdir(parents=True, exist_ok=True)

    search_terms = [q.strip() for q in (queries or []) if isinstance(q, str) and q.strip()]
    for fb in FALLBACK_QUERIES:
        if fb not in search_terms:
            search_terms.append(fb)

    seen_ids: set[str] = set()
    downloaded: list[str] = []

    for term in search_terms:
        if len(downloaded) >= count:
            break
        candidates = _search_pexels(term, pexels_key) + _search_pixabay(term, pixabay_key)
        for cand in candidates:
            if len(downloaded) >= count:
                break
            cid = cand["id"]
            if cid in seen_ids:
                continue
            seen_ids.add(cid)
            out_file = target_dir / f"broll_{len(downloaded) + 1}_{cid}.mp4"
            if _download_clip(cand["url"], out_file):
                downloaded.append(str(out_file))

    if not downloaded:
        raise RuntimeError(f"Failed to fetch any B-roll clips for queries={queries!r}")
    return downloaded


def main() -> None:
    """CLI readiness check for Pexels + Pixabay B-roll retrieval."""
    has_pexels = bool(os.getenv("PEXELS_API_KEY", "").strip())
    has_pixabay = bool(os.getenv("PIXABAY_API_KEY", "").strip())
    print(
        f"[fetch_broll] Ready (target={CLIPS_PER_REEL} clips/reel, "
        f"pexels={has_pexels}, pixabay={has_pixabay})."
    )


if __name__ == "__main__":
    main()
