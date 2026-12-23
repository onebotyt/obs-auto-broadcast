"""Multi-platform broadcast orchestrator & deduplication coordinator."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from core.config import ACTIVE_BROADCAST_FILE, load_broadcast_state, save_broadcast_state
from core.platforms import kick, twitch, youtube


def get_enabled_platforms(cfg: dict[str, Any], requested: list[str] | None = None) -> list[str]:
    """Resolve active platform list from config and optional explicit override."""
    supported = ("youtube", "twitch", "kick")
    if requested:
        return [p.lower() for p in requested if p.lower() in supported]
    return [p for p in supported if cfg.get(p, {}).get("enabled", False)]


def check_recent_antigravity_broadcast(
    window_seconds: int = 180,
    state_file: Path | None = None,
) -> dict[str, Any] | None:
    """Return unconsumed Antigravity broadcast state if created within window_seconds."""
    state = load_broadcast_state(state_file=state_file)
    if not state:
        return None
    if state.get("source") != "antigravity" or state.get("consumed"):
        return None
    created_at = float(state.get("created_at", 0))
    if (time.time() - created_at) <= window_seconds:
        return state
    return None


def mark_broadcast_consumed(state: dict[str, Any], state_file: Path | None = None) -> None:
    """Mark an Antigravity or staged broadcast state as consumed so OBS won't duplicate."""
    updated = dict(state)
    updated["consumed"] = True
    updated["consumed_at"] = time.time()
    save_broadcast_state(updated, state_file=state_file)


def get_staged_broadcast(state_file: Path | None = None) -> dict[str, Any] | None:
    """Return an unconsumed staged metadata payload prepared for the next manual OBS start."""
    state = load_broadcast_state(state_file=state_file)
    if not state:
        return None
    if state.get("source") == "staged" and not state.get("consumed"):
        return state
    return None


def create_and_update_broadcasts(
    cfg: dict[str, Any],
    title: str,
    description: str,
    thumbnail_path: str | Path | None = None,
    category: str | None = None,
    tags: list[str] | None = None,
    platforms: list[str] | None = None,
    source: str = "antigravity",
    dry_run: bool = False,
    tokens_dir: Path | None = None,
    state_file: Path | None = None,
) -> dict[str, Any]:
    """Create/update broadcasts across all enabled platforms and record dedup state."""
    targets = get_enabled_platforms(cfg, requested=platforms)
    effective_category = category or cfg.get("defaults", {}).get("category", "Just Chatting")
    effective_tags = tags if tags is not None else list(cfg.get("defaults", {}).get("tags", []))
    language = cfg.get("defaults", {}).get("language", "en")

    results: dict[str, Any] = {}
    errors: dict[str, str] = {}

    if not targets:
        errors["config"] = (
            "No streaming platforms enabled. Set enabled: true for youtube, twitch, or kick "
            "in config.json (or pass --platforms)."
        )

    for platform in targets:
        if dry_run:
            results[platform] = {
                "platform": platform,
                "ok": True,
                "dry_run": True,
                "title": title,
                "description": description if platform == "youtube" else "(not used by platform API)",
                "category": effective_category,
                "tags": effective_tags,
                "thumbnail_path": str(thumbnail_path) if (thumbnail_path and platform == "youtube") else None,
            }
            continue

        try:
            if platform == "youtube":
                results["youtube"] = youtube.create_broadcast(
                    cfg=cfg["youtube"],
                    title=title,
                    description=description,
                    thumbnail_path=thumbnail_path,
                    tags=effective_tags,
                    tokens_dir=tokens_dir,
                )
            elif platform == "twitch":
                results["twitch"] = twitch.update_channel(
                    cfg=cfg["twitch"],
                    title=title,
                    category=effective_category,
                    tags=effective_tags,
                    language=language,
                    tokens_dir=tokens_dir,
                )
            elif platform == "kick":
                results["kick"] = kick.update_channel(
                    cfg=cfg["kick"],
                    title=title,
                    category=effective_category,
                    tags=effective_tags,
                    tokens_dir=tokens_dir,
                )
        except Exception as exc:
            errors[platform] = str(exc)
            results[platform] = {"platform": platform, "ok": False, "error": str(exc)}

    summary = {
        "source": source,
        "created_at": time.time(),
        "consumed": False,
        "dry_run": dry_run,
        "title": title,
        "description": description,
        "category": effective_category,
        "tags": effective_tags,
        "thumbnail_path": str(thumbnail_path) if thumbnail_path else None,
        "platforms": results,
        "errors": errors,
        "ok": len(results) > 0 and len(errors) == 0,
    }

    if not dry_run:
        save_broadcast_state(summary, state_file=state_file or ACTIVE_BROADCAST_FILE)

    return summary
