"""YouTube Live Data API v3 client using pure requests.

Creates a new liveBroadcast, binds it to a liveStream (so OBS RTMP pushes
straight into it), and uploads a custom 16:9 thumbnail (<2 MB).
"""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from core.config import is_token_expired, load_token, save_token

TOKEN_URL = "https://oauth2.googleapis.com/token"
API_BASE = "https://youtube.googleapis.com/youtube/v3"
UPLOAD_BASE = "https://youtube.googleapis.com/upload/youtube/v3"
MAX_THUMBNAIL_BYTES = 2 * 1024 * 1024  # 2 MB YouTube limit


def _refresh_access_token(cfg: dict[str, Any], token_data: dict[str, Any], tokens_dir: Path | None = None) -> str:
    refresh_token = token_data.get("refresh_token")
    if not refresh_token:
        raise RuntimeError("YouTube token missing refresh_token. Run: python auth_setup.py youtube")

    resp = requests.post(
        TOKEN_URL,
        data={
            "client_id": cfg["client_id"],
            "client_secret": cfg["client_secret"],
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=20,
    )
    if not resp.ok:
        raise RuntimeError(f"YouTube token refresh failed ({resp.status_code}): {resp.text}")

    new_data = resp.json()
    # Google does not always return refresh_token on refresh
    new_data.setdefault("refresh_token", refresh_token)
    save_token("youtube", new_data, tokens_dir=tokens_dir)
    return new_data["access_token"]


def get_access_token(cfg: dict[str, Any], tokens_dir: Path | None = None) -> str:
    token_data = load_token("youtube", tokens_dir=tokens_dir)
    if not token_data:
        raise RuntimeError("YouTube not authorized yet. Run: python auth_setup.py youtube")
    if is_token_expired(token_data):
        return _refresh_access_token(cfg, token_data, tokens_dir=tokens_dir)
    return token_data["access_token"]


def prepare_thumbnail_bytes(image_path: str | Path, max_bytes: int = MAX_THUMBNAIL_BYTES) -> tuple[bytes, str]:
    """Ensure thumbnail fits YouTube limits (1280x720, JPEG/PNG, <= 2 MB)."""
    path = Path(image_path)
    if not path.exists():
        raise FileNotFoundError(f"Thumbnail file not found: {path}")

    raw = path.read_bytes()
    ext = path.suffix.lower()
    if len(raw) <= max_bytes and ext in (".jpg", ".jpeg", ".png"):
        mime = "image/png" if ext == ".png" else "image/jpeg"
        return raw, mime

    # Resize/compress via Pillow if oversized or unsupported format (e.g. WebP)
    from PIL import Image

    with Image.open(path) as img:
        rgb = img.convert("RGB")
        # Fit into 1280x720 using cover crop to preserve 16:9 aspect ratio
        target_w, target_h = 1280, 720
        src_ratio = rgb.width / max(rgb.height, 1)
        tgt_ratio = target_w / target_h
        if abs(src_ratio - tgt_ratio) > 0.02:
            if src_ratio > tgt_ratio:
                new_w = int(rgb.height * tgt_ratio)
                left = (rgb.width - new_w) // 2
                rgb = rgb.crop((left, 0, left + new_w, rgb.height))
            else:
                new_h = int(rgb.width / tgt_ratio)
                top = (rgb.height - new_h) // 2
                rgb = rgb.crop((0, top, rgb.width, top + new_h))
        if rgb.size != (target_w, target_h):
            rgb = rgb.resize((target_w, target_h), Image.Resampling.LANCZOS)

        for quality in (92, 85, 78, 70, 60):
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=quality, optimize=True)
            data = buf.getvalue()
            if len(data) <= max_bytes:
                return data, "image/jpeg"

    raise RuntimeError("Could not compress thumbnail below YouTube's 2 MB limit.")


def _resolve_stream_id(headers: dict[str, str], cfg: dict[str, Any]) -> str:
    configured = (cfg.get("stream_id") or "").strip()
    if configured:
        return configured

    resp = requests.get(
        f"{API_BASE}/liveStreams",
        headers=headers,
        params={"part": "id,snippet,status", "mine": "true", "maxResults": 10},
        timeout=20,
    )
    if not resp.ok:
        raise RuntimeError(f"YouTube liveStreams.list failed ({resp.status_code}): {resp.text}")

    items = resp.json().get("items", [])
    if not items:
        raise RuntimeError(
            "No reusable YouTube liveStream found. Create a stream key in YouTube Studio "
            "or set youtube.stream_id in config.json."
        )
    # Prefer the default stream if present, otherwise first available
    for item in items:
        if item.get("snippet", {}).get("isDefaultStream"):
            return item["id"]
    return items[0]["id"]


def create_broadcast(
    cfg: dict[str, Any],
    title: str,
    description: str,
    thumbnail_path: str | Path | None = None,
    tags: list[str] | None = None,
    tokens_dir: Path | None = None,
) -> dict[str, Any]:
    """Create a YouTube liveBroadcast, bind it to the stream key, and upload thumbnail."""
    access_token = get_access_token(cfg, tokens_dir=tokens_dir)
    headers = {"Authorization": f"Bearer {access_token}"}

    scheduled_start = (datetime.now(timezone.utc) + timedelta(seconds=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
    safe_title = title.strip()[:100]  # YouTube max 100 chars
    safe_desc = description.strip()[:5000]  # YouTube max 5000 chars

    insert_body: dict[str, Any] = {
        "snippet": {
            "title": safe_title,
            "description": safe_desc,
            "scheduledStartTime": scheduled_start,
        },
        "status": {
            "privacyStatus": cfg.get("privacy_status", "unlisted"),
            "selfDeclaredMadeForKids": bool(cfg.get("made_for_kids", False)),
        },
        "contentDetails": {
            "enableAutoStart": bool(cfg.get("enable_auto_start", True)),
            "enableAutoStop": bool(cfg.get("enable_auto_stop", True)),
            "enableDvr": bool(cfg.get("enable_dvr", True)),
            "latencyPreference": cfg.get("latency_preference", "ultraLow"),
        },
    }

    resp = requests.post(
        f"{API_BASE}/liveBroadcasts",
        headers={**headers, "Content-Type": "application/json"},
        params={"part": "snippet,status,contentDetails"},
        json=insert_body,
        timeout=25,
    )
    if not resp.ok:
        raise RuntimeError(f"YouTube liveBroadcasts.insert failed ({resp.status_code}): {resp.text}")

    broadcast = resp.json()
    broadcast_id = broadcast["id"]
    warnings: list[str] = []

    # Bind broadcast to existing liveStream so OBS stream key goes straight to it
    stream_id = _resolve_stream_id(headers, cfg)
    bind_resp = requests.post(
        f"{API_BASE}/liveBroadcasts/bind",
        headers=headers,
        params={"id": broadcast_id, "part": "id,contentDetails", "streamId": stream_id},
        timeout=20,
    )
    if not bind_resp.ok:
        raise RuntimeError(f"YouTube liveBroadcasts.bind failed ({bind_resp.status_code}): {bind_resp.text}")

    # Apply tags/category on the underlying video resource (optional best-effort)
    category_id = str(cfg.get("category_id") or "").strip()
    if tags or category_id:
        vid_snippet: dict[str, Any] = {
            "title": safe_title,
            "description": safe_desc,
        }
        if category_id:
            vid_snippet["categoryId"] = category_id
        if tags:
            vid_snippet["tags"] = [t.strip() for t in tags if t.strip()][:20]
        upd_resp = requests.put(
            f"{API_BASE}/videos",
            headers={**headers, "Content-Type": "application/json"},
            params={"part": "snippet"},
            json={"id": broadcast_id, "snippet": vid_snippet},
            timeout=20,
        )
        if not upd_resp.ok:
            warnings.append(f"Could not set video tags/category ({upd_resp.status_code}): {upd_resp.text}")

    # Upload custom thumbnail
    thumbnail_uploaded = False
    if thumbnail_path:
        try:
            thumb_bytes, mime = prepare_thumbnail_bytes(thumbnail_path)
            thumb_resp = requests.post(
                f"{UPLOAD_BASE}/thumbnails/set",
                headers={**headers, "Content-Type": mime},
                params={"videoId": broadcast_id, "uploadType": "media"},
                data=thumb_bytes,
                timeout=30,
            )
            if thumb_resp.ok:
                thumbnail_uploaded = True
            else:
                hint = ""
                if thumb_resp.status_code == 403:
                    hint = " (Hint: verify your YouTube account to enable custom thumbnails.)"
                warnings.append(
                    f"Thumbnail upload failed ({thumb_resp.status_code}): {thumb_resp.text}{hint}"
                )
        except Exception as exc:
            warnings.append(f"Thumbnail preparation/upload failed: {exc}")

    return {
        "platform": "youtube",
        "ok": True,
        "broadcast_id": broadcast_id,
        "stream_id": stream_id,
        "title": safe_title,
        "privacy_status": insert_body["status"]["privacyStatus"],
        "url": f"https://www.youtube.com/watch?v={broadcast_id}",
        "studio_url": f"https://studio.youtube.com/video/{broadcast_id}/livestreaming",
        "thumbnail_uploaded": thumbnail_uploaded,
        "warnings": warnings,
    }
