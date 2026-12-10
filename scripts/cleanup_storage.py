"""
cleanup_storage.py — Weekly cleanup for studio-repo:
1. Delete temporary .mp4 assets older than 24h from GitHub Releases via GITHUB_TOKEN.
2. Prune oversized state arrays in data/*.json and remove stray local media temp files.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from studio_common import DATA_DIR, REPO_ROOT, load_json, save_json

MAX_ASSET_AGE_HOURS = 24


def cleanup_old_release_mp4_assets(max_age_hours: int = MAX_ASSET_AGE_HOURS) -> int:
    """Delete GitHub Release .mp4 assets older than 24 hours via GitHub REST API."""
    token = os.getenv("GITHUB_TOKEN", "").strip()
    repo = os.getenv("GITHUB_REPOSITORY", "").strip()
    if not token or not repo:
        print("[cleanup_storage] GITHUB_TOKEN or GITHUB_REPOSITORY unset; skipping GitHub Release cleanup.")
        return 0

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
    }
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
    deleted = 0

    try:
        rel_resp = requests.get(
            f"https://api.github.com/repos/{repo}/releases",
            headers=headers,
            params={"per_page": 20},
            timeout=25,
        )
        rel_resp.raise_for_status()
        releases = rel_resp.json()
        if not isinstance(releases, list):
            return 0

        for rel in releases:
            for asset in rel.get("assets") or []:
                name = str(asset.get("name") or "")
                if not name.lower().endswith(".mp4"):
                    continue
                created_raw = str(asset.get("created_at") or "")
                if not created_raw:
                    continue
                created_dt = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
                if created_dt < cutoff:
                    asset_id = asset.get("id")
                    del_resp = requests.delete(
                        f"https://api.github.com/repos/{repo}/releases/assets/{asset_id}",
                        headers=headers,
                        timeout=20,
                    )
                    if del_resp.status_code in (200, 204):
                        deleted += 1
                        print(f"[cleanup_storage] Deleted expired Release MP4 asset: {name}")
    except Exception as exc:
        print(f"[cleanup_storage] Warning during Release asset cleanup: {exc}")

    return deleted


def prune_state_files() -> None:
    """Keep state JSON arrays bounded so git history stays fast and compact."""
    list_caps = {
        "posted_reels.json": 500,
        "posted_bluesky_hashes.json": 1000,
        "posted_pinterest_hashes.json": 1000,
    }
    for filename, cap in list_caps.items():
        path = DATA_DIR / filename
        data = load_json(path, default=None)
        if isinstance(data, list) and len(data) > cap:
            save_json(path, data[-cap:])
            print(f"[cleanup_storage] Pruned {filename} to last {cap} items.")

    replied_path = DATA_DIR / "replied_comments.json"
    replied = load_json(replied_path, default=None)
    if isinstance(replied, dict) and isinstance(replied.get("replied_ids"), list):
        if len(replied["replied_ids"]) > 2000:
            replied["replied_ids"] = replied["replied_ids"][-2000:]
            save_json(replied_path, replied)
            print("[cleanup_storage] Pruned replied_comments.json to last 2000 IDs.")

    photo_path = DATA_DIR / "photo_dispatch_state.json"
    photo_state = load_json(photo_path, default=None)
    if isinstance(photo_state, dict):
        changed = False
        if isinstance(photo_state.get("posted_slugs"), list) and len(photo_state["posted_slugs"]) > 500:
            photo_state["posted_slugs"] = photo_state["posted_slugs"][-500:]
            changed = True
        if isinstance(photo_state.get("history"), list) and len(photo_state["history"]) > 300:
            photo_state["history"] = photo_state["history"][-300:]
            changed = True
        if changed:
            save_json(photo_path, photo_state)
            print("[cleanup_storage] Pruned photo_dispatch_state.json.")


def remove_local_temp_media() -> int:
    """Remove any accidental local .mp4/.wav files inside studio-repo."""
    removed = 0
    for pattern in ("*.mp4", "*.wav"):
        for file_path in REPO_ROOT.rglob(pattern):
            try:
                file_path.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def main() -> None:
    """Entry point for weekly studio storage hygiene."""
    deleted_assets = cleanup_old_release_mp4_assets()
    prune_state_files()
    removed_local = remove_local_temp_media()
    print(
        f"[cleanup_storage] Done (release_mp4_deleted={deleted_assets}, "
        f"local_temp_removed={removed_local})."
    )


if __name__ == "__main__":
    main()
