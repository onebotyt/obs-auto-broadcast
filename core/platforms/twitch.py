"""Twitch Helix API client for updating live stream metadata.

Note: Twitch does not expose a separate "create broadcast" or custom live
thumbnail upload API — it uses a persistent channel updated via PATCH /helix/channels.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import requests

from core.config import is_token_expired, load_token, save_token

TOKEN_URL = "https://id.twitch.tv/oauth2/token"
API_BASE = "https://api.twitch.tv/helix"


def _refresh_access_token(cfg: dict[str, Any], token_data: dict[str, Any], tokens_dir: Path | None = None) -> str:
    refresh_token = token_data.get("refresh_token")
    if not refresh_token:
        raise RuntimeError("Twitch token missing refresh_token. Run: python auth_setup.py twitch")

    resp = requests.post(
        TOKEN_URL,
        data={
            "client_id": cfg["client_id"],
            "client_secret": cfg["client_secret"],
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        },
        timeout=20,
    )
    if not resp.ok:
        raise RuntimeError(f"Twitch token refresh failed ({resp.status_code}): {resp.text}")

    new_data = resp.json()
    new_data.setdefault("refresh_token", refresh_token)
    save_token("twitch", new_data, tokens_dir=tokens_dir)
    return new_data["access_token"]


def get_access_token(cfg: dict[str, Any], tokens_dir: Path | None = None) -> str:
    token_data = load_token("twitch", tokens_dir=tokens_dir)
    if not token_data:
        raise RuntimeError("Twitch not authorized yet. Run: python auth_setup.py twitch")
    if is_token_expired(token_data):
        return _refresh_access_token(cfg, token_data, tokens_dir=tokens_dir)
    return token_data["access_token"]


def _headers(cfg: dict[str, Any], access_token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {access_token}",
        "Client-Id": cfg["client_id"],
        "Content-Type": "application/json",
    }


def _resolve_broadcaster_info(headers: dict[str, str], cfg: dict[str, Any]) -> tuple[str, str | None]:
    configured = str(cfg.get("broadcaster_id") or "").strip()
    if configured:
        return configured, None

    resp = requests.get(f"{API_BASE}/users", headers=headers, timeout=20)
    if not resp.ok:
        raise RuntimeError(f"Twitch GET /users failed ({resp.status_code}): {resp.text}")

    data = resp.json().get("data", [])
    if not data:
        raise RuntimeError("Twitch GET /users returned no user data.")
    return data[0]["id"], data[0].get("login")


def search_category_id(headers: dict[str, str], category_name: str) -> tuple[str | None, str | None]:
    """Return (game_id, matched_name) for a Twitch category query."""
    if not category_name.strip():
        return None, None
    resp = requests.get(
        f"{API_BASE}/search/categories",
        headers=headers,
        params={"query": category_name.strip(), "first": 5},
        timeout=20,
    )
    if not resp.ok:
        return None, None

    items = resp.json().get("data", [])
    if not items:
        return None, None

    target_lower = category_name.strip().lower()
    for item in items:
        if item.get("name", "").lower() == target_lower:
            return item["id"], item["name"]
    return items[0]["id"], items[0]["name"]


def sanitize_twitch_tags(tags: list[str] | None) -> list[str]:
    """Twitch allows up to 10 tags, each up to 25 chars, no spaces/special punctuation."""
    if not tags:
        return []
    cleaned: list[str] = []
    for raw in tags:
        # Remove spaces because Twitch tags cannot contain whitespace
        tag = "".join(ch for ch in raw.strip() if ch.isalnum())[:25]
        if tag and tag.lower() not in {t.lower() for t in cleaned}:
            cleaned.append(tag)
        if len(cleaned) >= 10:
            break
    return cleaned


def update_channel(
    cfg: dict[str, Any],
    title: str,
    category: str | None = None,
    tags: list[str] | None = None,
    language: str = "en",
    tokens_dir: Path | None = None,
) -> dict[str, Any]:
    """Update Twitch channel title, category, language, and tags."""
    access_token = get_access_token(cfg, tokens_dir=tokens_dir)
    headers = _headers(cfg, access_token)
    broadcaster_id, login = _resolve_broadcaster_info(headers, cfg)

    safe_title = title.strip()[:140]  # Twitch max 140 chars
    body: dict[str, Any] = {"title": safe_title}
    if language:
        body["broadcaster_language"] = language[:2].lower()

    warnings: list[str] = []
    matched_category: str | None = None
    if category:
        game_id, matched_category = search_category_id(headers, category)
        if game_id:
            body["game_id"] = game_id
        else:
            warnings.append(f"Twitch category '{category}' not found; leaving existing category unchanged.")

    cleaned_tags = sanitize_twitch_tags(tags)
    if cleaned_tags:
        body["tags"] = cleaned_tags

    resp = requests.patch(
        f"{API_BASE}/channels",
        headers=headers,
        params={"broadcaster_id": broadcaster_id},
        json=body,
        timeout=20,
    )
    if not resp.ok:
        raise RuntimeError(f"Twitch PATCH /channels failed ({resp.status_code}): {resp.text}")

    warnings.append("Twitch uses auto-captured live thumbnails; custom thumbnail upload is not supported by Helix API.")

    return {
        "platform": "twitch",
        "ok": True,
        "broadcaster_id": broadcaster_id,
        "title": safe_title,
        "category": matched_category or category,
        "tags": cleaned_tags,
        "url": f"https://www.twitch.tv/{login}" if login else f"https://dashboard.twitch.tv/u/{broadcaster_id}/stream-manager",
        "warnings": warnings,
    }
