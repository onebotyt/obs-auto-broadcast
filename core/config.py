"""Configuration, OAuth token storage, and state management utilities."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.json"
DEFAULT_TOKENS_DIR = PROJECT_ROOT / "tokens"
DEFAULT_STATE_DIR = PROJECT_ROOT / "state"
ACTIVE_BROADCAST_FILE = DEFAULT_STATE_DIR / "active_broadcast.json"


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge override into base without mutating inputs."""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load config.json merged over config.example.json with env var overrides."""
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    example_path = PROJECT_ROOT / "config.example.json"

    base: dict[str, Any] = {}
    if example_path.exists():
        base = json.loads(example_path.read_text(encoding="utf-8"))

    if path.exists():
        user_cfg = json.loads(path.read_text(encoding="utf-8"))
        cfg = deep_merge(base, user_cfg)
    else:
        cfg = base

    # Optional environment variable overrides (handy for CI / Antigravity secrets)
    env_map = {
        ("obs_websocket", "password"): "OBS_WS_PASSWORD",
        ("ai", "gemini_api_key"): "GEMINI_API_KEY",
        ("youtube", "client_id"): "YOUTUBE_CLIENT_ID",
        ("youtube", "client_secret"): "YOUTUBE_CLIENT_SECRET",
        ("twitch", "client_id"): "TWITCH_CLIENT_ID",
        ("twitch", "client_secret"): "TWITCH_CLIENT_SECRET",
        ("kick", "client_id"): "KICK_CLIENT_ID",
        ("kick", "client_secret"): "KICK_CLIENT_SECRET",
    }
    for (section, key), env_name in env_map.items():
        val = os.environ.get(env_name)
        if val:
            cfg.setdefault(section, {})[key] = val

    return cfg


def save_json_atomic(path: Path, data: dict[str, Any]) -> None:
    """Write JSON atomically so OBS and CLI never read a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def load_token(platform: str, tokens_dir: Path | None = None) -> dict[str, Any] | None:
    """Load saved OAuth token JSON for a platform."""
    tdir = tokens_dir or DEFAULT_TOKENS_DIR
    token_file = tdir / f"{platform}.json"
    if not token_file.exists():
        return None
    return json.loads(token_file.read_text(encoding="utf-8"))


def save_token(platform: str, token_data: dict[str, Any], tokens_dir: Path | None = None) -> Path:
    """Persist OAuth token JSON with computed expires_at epoch timestamp."""
    tdir = tokens_dir or DEFAULT_TOKENS_DIR
    data = dict(token_data)
    if "expires_in" in data and "expires_at" not in data:
        data["expires_at"] = time.time() + int(data["expires_in"])
    token_file = tdir / f"{platform}.json"
    save_json_atomic(token_file, data)
    return token_file


def is_token_expired(token_data: dict[str, Any], skew_seconds: int = 120) -> bool:
    """Return True if token is missing expiry or expires within skew_seconds."""
    expires_at = token_data.get("expires_at")
    if not expires_at:
        return True
    return time.time() >= (float(expires_at) - skew_seconds)


def save_broadcast_state(payload: dict[str, Any], state_file: Path | None = None) -> Path:
    """Write active or staged broadcast state for deduplication between Antigravity and OBS."""
    target = state_file or ACTIVE_BROADCAST_FILE
    save_json_atomic(target, payload)
    return target


STREAM_HISTORY_FILE = DEFAULT_STATE_DIR / "stream_history.json"


def load_broadcast_state(state_file: Path | None = None) -> dict[str, Any] | None:
    """Read active/staged broadcast state file if present and valid."""
    target = state_file or ACTIVE_BROADCAST_FILE
    if not target.exists():
        return None
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def load_stream_history(history_file: Path | None = None, limit: int = 10) -> list[dict[str, Any]]:
    """Return most recent stream metadata entries (newest first)."""
    target = history_file or STREAM_HISTORY_FILE
    if not target.exists():
        return []
    try:
        items = json.loads(target.read_text(encoding="utf-8")).get("streams", [])
        return list(items)[:limit]
    except (json.JSONDecodeError, OSError, AttributeError):
        return []


def record_stream_history(
    title: str,
    category: str = "",
    tags: list[str] | None = None,
    description: str = "",
    history_file: Path | None = None,
    max_items: int = 15,
) -> None:
    """Remember a recent stream so future dock chats need minimal input."""
    target = history_file or STREAM_HISTORY_FILE
    items = load_stream_history(target, limit=max_items)
    entry = {
        "ts": time.time(),
        "title": title,
        "category": category,
        "tags": list(tags or []),
        "description": description[:240],
    }
    items.insert(0, entry)
    save_json_atomic(target, {"streams": items[:max_items]})
