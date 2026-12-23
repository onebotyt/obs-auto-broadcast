"""OBS Studio Python Script: Auto-Broadcast Plugin (Windows / macOS / Linux).

Load inside OBS Studio via:
  Tools -> Scripts -> '+' -> select this file (obs_auto_broadcast.py)

How it works with Antigravity:
  1. When you tell Antigravity "start streaming <topic>", Antigravity generates
     the title, description, tags, and thumbnail, runs `go_live.py --start-obs`,
     and writes `state/active_broadcast.json`. When OBS fires STREAMING_STARTING,
     this script sees the fresh Antigravity broadcast and skips duplicating it.
  2. When you click "Start Streaming" manually in OBS:
     - If Antigravity staged metadata (`--stage-only`), this script publishes it.
     - Otherwise, if fallback is enabled, it generates a fresh title, description,
       and 1280x720 thumbnail (Gemini API or template + scene screenshot) and
       creates/updates broadcasts on all enabled platforms in a background thread.
"""

from __future__ import annotations

import queue
import sys
import threading
import traceback
from pathlib import Path
from typing import Any

# Ensure `core/` is importable when OBS loads this script from any working dir
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from core.config import DEFAULT_CONFIG_PATH, PROJECT_ROOT, load_config
from core.metadata_gen import generate_fallback_metadata
from core.obs_control import save_scene_screenshot
from core.obs_multistream import MultiStreamManager, get_enabled_targets
from core.orchestrator import (
    check_recent_antigravity_broadcast,
    create_and_update_broadcasts,
    get_enabled_platforms,
    get_staged_broadcast,
    mark_broadcast_consumed,
)

try:
    import obspython as obs  # type: ignore
except ImportError:
    obs = None  # Allows syntax checks / unit tests outside OBS

_log_queue: queue.Queue[tuple[int, str]] = queue.Queue()
_worker_lock = threading.Lock()
_settings_state: dict[str, Any] = {
    "config_path": str(DEFAULT_CONFIG_PATH),
    "auto_on_manual_start": True,
    "enable_multistream": True,
    "topic_override": "",
}


def _queue_log(message: str, is_error: bool = False) -> None:
    level = (obs.LOG_ERROR if is_error else obs.LOG_INFO) if obs else 0
    _log_queue.put((level, f"[AutoBroadcast] {message}"))


_multistream = MultiStreamManager(log_fn=_queue_log)


def _flush_logs() -> None:
    """Called on OBS main thread via timer so worker threads stay thread-safe."""
    if obs is None:
        return
    while True:
        try:
            level, msg = _log_queue.get_nowait()
        except queue.Empty:
            break
        obs.script_log(level, msg)


def _get_current_scene_name() -> str:
    """Read active OBS scene name safely (call only from OBS main thread)."""
    if obs is None:
        return "Main"
    source = obs.obs_frontend_get_current_scene()
    if source is None:
        return "Main"
    try:
        return obs.obs_source_get_name(source) or "Main"
    finally:
        obs.obs_source_release(source)


def _run_broadcast_worker(scene_name: str, dry_run: bool = False) -> None:
    if not _worker_lock.acquire(blocking=False):
        _queue_log("Broadcast job already running; skipping overlapping trigger.")
        return

    try:
        cfg_path = _settings_state.get("config_path") or str(DEFAULT_CONFIG_PATH)
        cfg = load_config(cfg_path)
        window = int(cfg.get("defaults", {}).get("dedup_window_seconds", 180))

        if not dry_run:
            # 1) Did Antigravity just create a broadcast and start OBS?
            recent = check_recent_antigravity_broadcast(window_seconds=window)
            if recent:
                mark_broadcast_consumed(recent)
                _queue_log(
                    f"Detected recent Antigravity broadcast '{recent.get('title', '')}' — "
                    "skipping duplicate creation."
                )
                return

            # 2) Did Antigravity stage metadata for this manual start?
            staged = get_staged_broadcast()
            if staged:
                _queue_log(f"Publishing staged Antigravity broadcast: {staged.get('title', '')}")
                result = create_and_update_broadcasts(
                    cfg=cfg,
                    title=staged["title"],
                    description=staged.get("description", ""),
                    thumbnail_path=staged.get("thumbnail_path"),
                    category=staged.get("category"),
                    tags=staged.get("tags"),
                    source="manual_from_staged",
                    dry_run=False,
                )
                mark_broadcast_consumed(staged)
                _log_result(result)
                return

        if not dry_run and not _settings_state.get("auto_on_manual_start", True):
            _queue_log("Auto-broadcast on manual Start Streaming is disabled in script settings.")
            return

        if not dry_run and not cfg.get("manual_stream_fallback", {}).get("enabled", True):
            _queue_log("manual_stream_fallback.enabled is false in config.json; skipping.")
            return

        # 3) Optional scene screenshot via obs-websocket (safe off main thread)
        screenshot_path: Path | None = None
        if cfg.get("manual_stream_fallback", {}).get("capture_obs_screenshot", True):
            try:
                shot_out = PROJECT_ROOT / "output" / "thumbnails" / "_last_scene.jpg"
                screenshot_path = save_scene_screenshot(cfg.get("obs_websocket", {}), shot_out)
                _queue_log(f"Captured scene screenshot: {screenshot_path.name}")
            except Exception as exc:
                _queue_log(f"Scene screenshot skipped (is obs-websocket configured?): {exc}")

        # 4) Generate metadata + thumbnail
        topic = (_settings_state.get("topic_override") or "").strip() or None
        meta = generate_fallback_metadata(
            cfg=cfg,
            scene_name=scene_name,
            topic=topic,
            screenshot_path=screenshot_path,
        )
        _queue_log(f"Generated metadata -> Title: {meta['title']}")
        _queue_log(f"Generated thumbnail -> {meta['thumbnail_path']}")

        # 5) Create/update broadcasts on all enabled platforms
        result = create_and_update_broadcasts(
            cfg=cfg,
            title=meta["title"],
            description=meta["description"],
            thumbnail_path=meta["thumbnail_path"],
            category=meta["category"],
            tags=meta["tags"],
            source="obs_manual",
            dry_run=dry_run,
        )
        _log_result(result)
    except Exception as exc:
        _queue_log(f"Error: {exc}\n{traceback.format_exc()}", is_error=True)
    finally:
        _worker_lock.release()


def _log_result(result: dict[str, Any]) -> None:
    prefix = "[DRY-RUN] " if result.get("dry_run") else ""
    for platform, info in result.get("platforms", {}).items():
        if info.get("ok"):
            url = info.get("url", "")
            thumb_note = ""
            if "thumbnail_uploaded" in info:
                thumb_note = f" | thumbnail={'OK' if info['thumbnail_uploaded'] else 'SKIPPED/FAILED'}"
            _queue_log(f"{prefix}{platform.upper()} OK: {url}{thumb_note}")
            for warn in info.get("warnings", []):
                _queue_log(f"  warning ({platform}): {warn}")
        else:
            _queue_log(f"{prefix}{platform.upper()} FAILED: {info.get('error')}", is_error=True)

    for key, err in result.get("errors", {}).items():
        if key not in result.get("platforms", {}):
            _queue_log(f"{prefix}{key}: {err}", is_error=True)


def _on_frontend_event(event: int) -> None:
    if obs is None:
        return
    if event == obs.OBS_FRONTEND_EVENT_STREAMING_STARTING:
        scene_name = _get_current_scene_name()
        _queue_log(f"Stream starting (scene: {scene_name}) — checking broadcast state...")
        thread = threading.Thread(
            target=_run_broadcast_worker,
            args=(scene_name, False),
            daemon=True,
        )
        thread.start()
    elif event == obs.OBS_FRONTEND_EVENT_STREAMING_STARTED:
        # Must run on OBS main thread: attach secondary RTMP outputs sharing primary encoders
        if _settings_state.get("enable_multistream", True):
            try:
                cfg = load_config(_settings_state.get("config_path") or str(DEFAULT_CONFIG_PATH))
                _multistream.start_secondary_outputs(obs, cfg)
            except Exception as exc:
                _queue_log(f"Multistream fan-out failed: {exc}", is_error=True)
    elif event in (obs.OBS_FRONTEND_EVENT_STREAMING_STOPPING, obs.OBS_FRONTEND_EVENT_STREAMING_STOPPED):
        if _multistream.active_names:
            _multistream.stop_secondary_outputs(obs)
        if event == obs.OBS_FRONTEND_EVENT_STREAMING_STOPPED:
            _queue_log("Stream stopped.")


def _on_test_dry_run_clicked(props: Any, prop: Any) -> bool:
    scene_name = _get_current_scene_name()
    _queue_log("Starting dry-run test (no live broadcasts will be created)...")
    thread = threading.Thread(
        target=_run_broadcast_worker,
        args=(scene_name, True),
        daemon=True,
    )
    thread.start()
    return False


def _on_reload_status_clicked(props: Any, prop: Any) -> bool:
    try:
        cfg = load_config(_settings_state.get("config_path") or str(DEFAULT_CONFIG_PATH))
        enabled = get_enabled_platforms(cfg)
        ms_cfg = cfg.get("multistream", {})
        ms_targets = [t["name"] for t in get_enabled_targets(cfg)]
        _queue_log(
            f"Config loaded OK. Platforms: {', '.join(enabled) if enabled else 'NONE'} | "
            f"Multistream: {'ON' if ms_cfg.get('enabled') else 'OFF'} "
            f"(mode={ms_cfg.get('mode', 'builtin')}, targets={', '.join(ms_targets) if ms_targets else 'none'})"
        )
    except Exception as exc:
        _queue_log(f"Failed to load config: {exc}", is_error=True)
    return False


# --- OBS Script API hooks ---

def script_description() -> str:
    return (
        "<h2>OBS Auto-Broadcast (Single Stream → Multi-Platform)</h2>"
        "<p>Automatically creates/updates broadcasts on <b>YouTube, Twitch, and Kick</b> "
        "with a fresh title, description, and thumbnail.</p>"
        "<p>Reuses your <b>single OBS stream encoder</b> to fan out simultaneously to extra "
        "RTMP/RTMPS targets (configured under <code>multistream</code> in <code>config.json</code>), "
        "and works seamlessly with Antigravity (<code>go_live.py --start-obs</code>).</p>"
    )


def script_defaults(settings: Any) -> None:
    if obs is None:
        return
    obs.obs_data_set_default_string(settings, "config_path", str(DEFAULT_CONFIG_PATH))
    obs.obs_data_set_default_bool(settings, "auto_on_manual_start", True)
    obs.obs_data_set_default_bool(settings, "enable_multistream", True)
    obs.obs_data_set_default_string(settings, "topic_override", "")


def script_properties() -> Any:
    if obs is None:
        return None
    props = obs.obs_properties_create()
    obs.obs_properties_add_path(
        props,
        "config_path",
        "config.json Path",
        obs.OBS_PATH_FILE,
        "JSON files (*.json);;All files (*.*)",
        str(PROJECT_ROOT),
    )
    obs.obs_properties_add_bool(
        props,
        "auto_on_manual_start",
        "Auto-generate & broadcast on manual Start Streaming",
    )
    obs.obs_properties_add_bool(
        props,
        "enable_multistream",
        "Single-encoder multistream fan-out (use multistream.targets)",
    )
    obs.obs_properties_add_text(
        props,
        "topic_override",
        "Manual Topic Override (optional)",
        obs.OBS_TEXT_DEFAULT,
    )
    obs.obs_properties_add_button(props, "btn_test_dry_run", "Test Dry-Run (No Live Broadcast)", _on_test_dry_run_clicked)
    obs.obs_properties_add_button(props, "btn_reload_status", "Check Config / Status", _on_reload_status_clicked)
    return props


def script_update(settings: Any) -> None:
    if obs is None:
        return
    _settings_state["config_path"] = obs.obs_data_get_string(settings, "config_path") or str(DEFAULT_CONFIG_PATH)
    _settings_state["auto_on_manual_start"] = obs.obs_data_get_bool(settings, "auto_on_manual_start")
    _settings_state["enable_multistream"] = obs.obs_data_get_bool(settings, "enable_multistream")
    _settings_state["topic_override"] = obs.obs_data_get_string(settings, "topic_override")


def script_load(settings: Any) -> None:
    if obs is None:
        return
    script_update(settings)
    obs.obs_frontend_add_event_callback(_on_frontend_event)
    obs.timer_add(_flush_logs, 250)
    _queue_log("Loaded successfully.")


def script_unload() -> None:
    if obs is None:
        return
    _multistream.stop_secondary_outputs(obs)
    obs.timer_remove(_flush_logs)
    obs.obs_frontend_remove_event_callback(_on_frontend_event)
