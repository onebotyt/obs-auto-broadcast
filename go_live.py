"""CLI entrypoint for Antigravity to generate/publish broadcasts and control OBS.

Examples:
  # Antigravity supplies title, description, thumbnail, creates broadcasts, starts OBS:
  python go_live.py \\
    --title "INSANE Elden Ring Boss Rush! | Live" \\
    --description "Taking down every boss on stream tonight!" \\
    --thumbnail "output/thumbnails/elden.jpg" \\
    --category "Elden Ring" \\
    --tags "eldenring,bossrush,live,gaming" \\
    --start-obs --json

  # Stage metadata for the next time you manually click Start Streaming in OBS:
  python go_live.py --title "..." --description "..." --thumbnail "..." --stage-only

  # Dry-run preview (no API calls, no OBS stream start):
  python go_live.py --topic "Late night Valorant ranked" --auto-metadata --dry-run --json

  # Check OBS status / stop stream:
  python go_live.py --status --json
  python go_live.py --stop-obs --json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from core.config import load_broadcast_state, load_config, save_broadcast_state
from core.metadata_gen import generate_fallback_metadata
from core.obs_control import (
    get_stream_status,
    multi_rtmp_start_all,
    multi_rtmp_stop_all,
    save_scene_screenshot,
    start_stream,
    stop_stream,
)
from core.obs_multistream import get_enabled_targets
from core.orchestrator import create_and_update_broadcasts


def _parse_tags(raw: str | None) -> list[str] | None:
    if raw is None:
        return None
    return [t.strip() for t in raw.split(",") if t.strip()]


def _parse_platforms(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    return [p.strip().lower() for p in raw.split(",") if p.strip()]


def _print_output(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return

    if "streaming" in payload:
        print(f"OBS streaming: {payload['streaming']} | scene: {payload.get('current_scene')}")
        return

    print(f"Title:    {payload.get('title')}")
    print(f"Category: {payload.get('category')}")
    if payload.get("thumbnail_path"):
        print(f"Thumb:    {payload.get('thumbnail_path')}")
    if payload.get("source") == "staged":
        print("Status:   STAGED (will publish automatically when you click Start Streaming in OBS)")
        return

    for platform, info in payload.get("platforms", {}).items():
        if info.get("ok"):
            tag = "[DRY-RUN] " if info.get("dry_run") else ""
            print(f"  {tag}{platform.upper()}: OK -> {info.get('url', '')}")
            for warn in info.get("warnings", []):
                print(f"    warning: {warn}")
        else:
            print(f"  {platform.upper()}: FAILED -> {info.get('error')}")

    for key, err in payload.get("errors", {}).items():
        if key not in payload.get("platforms", {}):
            print(f"  ERROR ({key}): {err}")

    if "obs" in payload:
        print(f"  OBS: {payload['obs']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create multi-platform broadcasts and control OBS.")
    parser.add_argument("--config", help="Path to config.json")
    parser.add_argument("--title", help="Broadcast title")
    parser.add_argument("--description", default="", help="Broadcast description (YouTube)")
    parser.add_argument("--thumbnail", help="Path to 16:9 thumbnail image (YouTube)")
    parser.add_argument("--category", help="Game/category name (Twitch, Kick)")
    parser.add_argument("--tags", help="Comma-separated tags")
    parser.add_argument("--platforms", help="Override enabled platforms, e.g. youtube,twitch,kick")
    parser.add_argument("--topic", help="Topic hint when using --auto-metadata")
    parser.add_argument("--auto-metadata", action="store_true", help="Auto-generate missing title/description/thumbnail")
    parser.add_argument("--capture-scene", action="store_true", help="Capture OBS scene screenshot for thumbnail backdrop")
    parser.add_argument("--start-obs", action="store_true", help="Start streaming in OBS after creating broadcasts")
    parser.add_argument("--stage-only", action="store_true", help="Save metadata so next manual OBS start publishes it")
    parser.add_argument("--dry-run", action="store_true", help="Simulate without calling APIs or starting OBS")
    parser.add_argument("--status", action="store_true", help="Print OBS status and latest broadcast state")
    parser.add_argument("--stop-obs", action="store_true", help="Stop streaming in OBS")
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)

    if args.status:
        ms_cfg = cfg.get("multistream", {})
        out: dict[str, Any] = {
            "active_broadcast": load_broadcast_state(),
            "multistream": {
                "enabled": bool(ms_cfg.get("enabled", False)),
                "mode": ms_cfg.get("mode", "builtin"),
                "targets": [t["name"] for t in get_enabled_targets(cfg)],
            },
        }
        try:
            out.update(get_stream_status(cfg.get("obs_websocket", {})))
        except Exception as exc:
            out["obs_error"] = str(exc)
        _print_output(out, args.json)
        return 0

    if args.stop_obs:
        ms_cfg = cfg.get("multistream", {})
        payload: dict[str, Any] = {"ok": True, "obs": stop_stream(cfg.get("obs_websocket", {}))}
        if ms_cfg.get("enabled") and ms_cfg.get("mode") == "multi_rtmp_ws":
            try:
                payload["multi_rtmp"] = multi_rtmp_stop_all(
                    cfg.get("obs_websocket", {}),
                    vendor_name=ms_cfg.get("multi_rtmp_vendor", "sorayuki.multi_rtmp"),
                )
            except Exception as exc:
                payload["multi_rtmp"] = {"error": str(exc)}
        _print_output(payload, args.json)
        return 0

    title = args.title
    description = args.description
    category = args.category
    tags = _parse_tags(args.tags)
    thumbnail_path = args.thumbnail

    if args.auto_metadata or not title:
        screenshot_path: Path | None = None
        if args.capture_scene:
            try:
                shot = Path(cfg.get("defaults", {}).get("thumbnail_dir", "output/thumbnails")) / "_scene_capture.jpg"
                screenshot_path = save_scene_screenshot(cfg.get("obs_websocket", {}), shot)
            except Exception as exc:
                if not args.json:
                    print(f"Warning: could not capture OBS scene screenshot: {exc}", file=sys.stderr)
        generated = generate_fallback_metadata(
            cfg=cfg,
            scene_name=args.topic or "Live Stream",
            topic=args.topic or title,
            screenshot_path=screenshot_path,
        )
        title = title or generated["title"]
        description = description or generated["description"]
        category = category or generated["category"]
        tags = tags if tags is not None else generated["tags"]
        thumbnail_path = thumbnail_path or generated["thumbnail_path"]

    if args.stage_only:
        payload = {
            "source": "staged",
            "created_at": time.time(),
            "consumed": False,
            "title": title,
            "description": description,
            "category": category or cfg.get("defaults", {}).get("category", "Just Chatting"),
            "tags": tags if tags is not None else list(cfg.get("defaults", {}).get("tags", [])),
            "thumbnail_path": str(Path(thumbnail_path).resolve()) if thumbnail_path else None,
            "ok": True,
        }
        save_broadcast_state(payload)
        _print_output(payload, args.json)
        return 0

    result = create_and_update_broadcasts(
        cfg=cfg,
        title=title,
        description=description,
        thumbnail_path=thumbnail_path,
        category=category,
        tags=tags,
        platforms=_parse_platforms(args.platforms),
        source="antigravity",
        dry_run=args.dry_run,
    )

    ms_cfg = cfg.get("multistream", {})
    result["multistream"] = {
        "enabled": bool(ms_cfg.get("enabled", False)),
        "mode": ms_cfg.get("mode", "builtin"),
        "targets": [t["name"] for t in get_enabled_targets(cfg)],
    }

    if args.start_obs and not args.dry_run:
        if result["ok"]:
            try:
                result["obs"] = start_stream(cfg.get("obs_websocket", {}))
                if ms_cfg.get("enabled") and ms_cfg.get("mode") == "multi_rtmp_ws":
                    try:
                        result["multi_rtmp"] = multi_rtmp_start_all(
                            cfg.get("obs_websocket", {}),
                            vendor_name=ms_cfg.get("multi_rtmp_vendor", "sorayuki.multi_rtmp"),
                        )
                    except Exception as exc:
                        result["multi_rtmp"] = {"started": False, "error": str(exc)}
            except Exception as exc:
                result["obs"] = {"started": False, "error": str(exc)}
                result["ok"] = False
        else:
            result["obs"] = {"started": False, "skipped_reason": "One or more platforms failed; OBS not started."}

    _print_output(result, args.json)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
