"""Kick Official Public API client (OAuth 2.1 + PKCE, api.kick.com/public).

Uses:
  - GET   /public/v2/categories?name=...&limit=10
  - PATCH /public/v1/channels
  - POST  https://id.kick.com/oauth/token (refresh)
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import requests

from core.config import is_token_expired, load_token, save_token

TOKEN_URL = "https://id.kick.com/oauth/token"
API_BASE = "https://api.kick.com/public"


def _refresh_access_token(cfg: dict[str, Any], token_data: dict[str, Any], tokens_dir: Path | None = None) -> str:
    refresh_token = token_data.get("refresh_token")
    if not refresh_token:
        raise RuntimeError("Kick token missing refresh_token. Run: python auth_setup.py kick")

    resp = requests.post(
        TOKEN_URL,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "grant_type": "refresh_token",
            "client_id": cfg["client_id"],
            "client_secret": cfg["client_secret"],
            "refresh_token": refresh_token,
        },
        timeout=20,
    )
    if not resp.ok:
        raise RuntimeError(f"Kick token refresh failed ({resp.status_code}): {resp.text}")

    new_data = resp.json()
    new_data.setdefault("refresh_token", refresh_token)
    save_token("kick", new_data, tokens_dir=tokens_dir)
    return new_data["access_token"]


def get_access_token(cfg: dict[str, Any], tokens_dir: Path | None = None) -> str:
    token_data = load_token("kick", tokens_dir=tokens_dir)
    if not token_data:
        raise RuntimeError("Kick not authorized yet. Run: python auth_setup.py kick")
    if is_token_expired(token_data):
        return _refresh_access_token(cfg, token_data, tokens_dir=tokens_dir)
    return token_data["access_token"]


def search_category_id(headers: dict[str, str], category_name: str) -> tuple[int | None, str | None]:
    """Search Kick Categories v2 endpoint and return (category_id, matched_name)."""
    if not category_name.strip():
        return None, None
    resp = requests.get(
        f"{API_BASE}/v2/categories",
        headers=headers,
        params={"name": category_name.strip(), "limit": 10},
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
            return int(item["id"]), item["name"]
    return int(items[0]["id"]), items[0]["name"]


def update_channel(
    cfg: dict[str, Any],
    title: str,
    category: str | None = None,
    tags: list[str] | None = None,
    tokens_dir: Path | None = None,
) -> dict[str, Any]:
    """Update Kick channel stream_title, category_id, and custom_tags."""
    access_token = get_access_token(cfg, tokens_dir=tokens_dir)
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
    }

    safe_title = title.strip()[:140]
    body: dict[str, Any] = {"stream_title": safe_title}
    warnings: list[str] = []

    matched_category: str | None = None
    if category:
        cat_id, matched_category = search_category_id(headers, category)
        if cat_id is not None:
            body["category_id"] = cat_id
        else:
            warnings.append(f"Kick category '{category}' not found; leaving existing category unchanged.")

    if tags:
        clean_tags = [t.strip()[:25] for t in tags if t.strip()][:10]
        if clean_tags:
            body["custom_tags"] = clean_tags

    resp = requests.patch(
        f"{API_BASE}/v1/channels",
        headers=headers,
        json=body,
        timeout=20,
    )
    if not resp.ok:
        raise RuntimeError(f"Kick PATCH /public/v1/channels failed ({resp.status_code}): {resp.text}")

    # Best-effort fetch channel slug so we can return a direct URL
    url = "https://dashboard.kick.com/stream"
    slug_resp = requests.get(f"{API_BASE}/v1/channels", headers=headers, timeout=15)
    if slug_resp.ok:
        channels = slug_resp.json().get("data", [])
        if channels and channels[0].get("slug"):
            url = f"https://kick.com/{channels[0]['slug']}"

    warnings.append("Kick Public API does not support custom live thumbnail uploads or per-stream descriptions.")

    return {
        "platform": "kick",
        "ok": True,
        "title": safe_title,
        "category": matched_category or category,
        "tags": body.get("custom_tags", []),
        "url": url,
        "warnings": warnings,
    }
