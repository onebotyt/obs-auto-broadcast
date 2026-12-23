"""OBS Studio Python Script: Auto-Broadcast Plugin + Chat Dock.

Load inside OBS Studio via:
  Tools -> Scripts -> '+' -> select this file (obs_auto_broadcast.py)

Then add the chat dock inside OBS Studio via:
  Docks -> Custom Browser Docks...
    Dock Name: Auto-Broadcast
    URL:       http://127.0.0.1:8787

Important:
  - Uses your exact OBS DEFAULT stream settings (`obs_frontend_streaming_start`).
  - Never modifies your encoder, bitrate, resolution, audio, or stream service.
  - Multistream fan-out only runs if you explicitly set `multistream.enabled: true`
    in config.json (off by default).
"""

from __future__ import annotations

import queue
import sys
import threading
import traceback
import webbrowser
from pathlib import Path
from typing import Any

# Ensure `core/` is importable when OBS loads this script from any working dir
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from core.config import DEFAULT_CONFIG_PATH, PROJECT_ROOT, load_config
from core.dock_server import DockServer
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
    obs = None  # Allows checks outside OBS

_log_queue: queue.Queue[tuple[int, str]] = queue.Queue()
_main_cmd_queue: queue.Queue[str] = queue.Queue()
_worker_lock = threading.Lock()
_settings_state: dict[str, Any] = {
    "config_path": str(DEFAULT_CONFIG_PATH),
    "auto_on_manual_start": True,
    "enable_multistream": False,
    "topic_override": "",
}
_obs_cache: dict[str, Any] = {
    "streaming": False,
    "scene": "Main",
}


def _queue_log(message: str, is_error: bool = False) -> None:
    level = (obs.LOG_ERROR if is_error else obs.LOG_INFO) if obs else 0
    _log_queue.put((level, f"[AutoBroadcast] {message}"))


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


def _request_start_stream() -> None:
    """Queue StartStream to execute on OBS main thread using OBS default settings."""
    _main_cmd_queue.put("start_stream")


def _request_stop_stream() -> None:
    """Queue StopStream to execute on OBS main thread."""
    _main_cmd_queue.put("stop_stream")


_multistream = MultiStreamManager(log_fn=_queue_log)
_dock_server = DockServer(
    config_path=DEFAULT_CONFIG_PATH,
    get_scene_fn=lambda: str(_obs_cache.get("scene") or "Main"),
    is_streaming_fn=lambda: bool(_obs_cache.get("streaming", False)),
    start_obs_fn=_request_start_stream,
    stop_obs_fn=_request_stop_stream,
    log_fn=_queue_log,
)


def _main_thread_tick() -> None:
    """Main-thread timer: flushes logs, updates cached OBS state, executes queued OBS actions."""
    if obs is None:
        return

    # Keep lightweight state cache updated for DockServer HTTP threads
    try:
        _obs_cache["streaming"] = bool(obs.obs_frontend_streaming_active())
        _obs_cache["scene"] = _get_current_scene_name()
    except Exception:
        pass

    # Execute Start/Stop commands queued from dock HTTP threads using OBS defaults
    while True:
        try:
            cmd = _main_cmd_queue.get_nowait()
        except queue.Empty:
            break
        if cmd == "start_stream":
            if not obs.obs_frontend_streaming_active():
                _queue_log("Starting OBS stream with your default OBS settings...")
                obs.obs_frontend_streaming_start()
        elif cmd == "stop_stream":
            if obs.obs_frontend_streaming_active():
                _queue_log("Stopping OBS stream...")
                obs.obs_frontend_streaming_stop()

    while True:
        try:
            level, msg = _log_queue.get_nowait()
        except queue.Empty:
            break
        obs.script_log(level, msg)


def _run_broadcast_worker(scene_name: str, dry_run: bool = False) -> None:
    if not _worker_lock.acquire(blocking=False):
        _queue_log("Broadcast job already running; skipping overlapping trigger.")
        return

    try:
        cfg_path = _settings_state.get("config_path") or str(DEFAULT_CONFIG_PATH)
        cfg = load_config(cfg_path)
        window = int(cfg.get("defaults", {}).get("dedup_window_seconds", 180))

        if not dry_run:
            # 1) Did the Dock / Antigravity CLI just publish a broadcast and start OBS?
            recent = check_recent_antigravity_broadcast(window_seconds=window)
            if recent:
                mark_broadcast_consumed(recent)
                _queue_log(
                    f"Detected recent Antigravity broadcast '{recent.get('title', '')}' — "
                    "skipping duplicate creation."
                )
                return

            # 2) Did the user stage metadata for this manual start?
            staged = get_staged_broadcast()
            if staged:
                _queue_log(f"Publishing staged broadcast: {staged.get('title', '')}")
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
                _queue_log(f"Scene screenshot skipped (optional): {exc}")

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


def _start_dock_server_from_cfg() -> None:
    cfg_path = _settings_state.get("config_path") or str(DEFAULT_CONFIG_PATH)
    _dock_server.config_path = Path(cfg_path)
    cfg = load_config(cfg_path)
    dock_cfg = cfg.get("dock", {})
    if dock_cfg.get("enabled", True):
        host = str(dock_cfg.get("host", "127.0.0.1"))
        port = int(dock_cfg.get("port", 8787))
        try:
            url = _dock_server.start(host=host, port=port)
            _queue_log(
                f"Add as OBS Dock: Docks -> Custom Browser Docks -> Name: Auto-Broadcast, URL: {url}"
            )
        except OSError as exc:
            _queue_log(f"Could not start dock server on {host}:{port}: {exc}", is_error=True)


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
        _obs_cache["streaming"] = True
        # Only runs if explicitly enabled (off by default to keep OBS defaults untouched)
        if _settings_state.get("enable_multistream", False):
            try:
                cfg = load_config(_settings_state.get("config_path") or str(DEFAULT_CONFIG_PATH))
                _multistream.start_secondary_outputs(obs, cfg)
            except Exception as exc:
                _queue_log(f"Multistream fan-out failed: {exc}", is_error=True)
    elif event in (obs.OBS_FRONTEND_EVENT_STREAMING_STOPPING, obs.OBS_FRONTEND_EVENT_STREAMING_STOPPED):
        if _multistream.active_names:
            _multistream.stop_secondary_outputs(obs)
        if event == obs.OBS_FRONTEND_EVENT_STREAMING_STOPPED:
            _obs_cache["streaming"] = False
            _queue_log("Stream stopped.")


def _on_open_dock_clicked(props: Any, prop: Any) -> bool:
    url = _dock_server.url
    _queue_log(f"Dock URL: {url} (add under Docks -> Custom Browser Docks)")
    webbrowser.open(url)
    return False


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
        ag = cfg.get("antigravity", {})
        ms_cfg = cfg.get("multistream", {})
        ms_targets = [t["name"] for t in get_enabled_targets(cfg)]
        _queue_log(
            f"Config OK | Dock: {_dock_server.url} | "
            f"Project: {ag.get('project_name') or ag.get('project_path') or 'not linked'} | "
            f"Platforms: {', '.join(enabled) if enabled else 'NONE'} | "
            f"Multistream: {'ON' if ms_cfg.get('enabled') else 'OFF'} "
            f"(targets={', '.join(ms_targets) if ms_targets else 'none'})"
        )
    except Exception as exc:
        _queue_log(f"Failed to load config: {exc}", is_error=True)
    return False


# --- OBS Script API hooks ---

def script_description() -> str:
    return (
        "<h2>OBS Auto-Broadcast + Antigravity Chat Dock</h2>"
        "<p>Starts a built-in chat dock at <code>http://127.0.0.1:8787</code>.</p>"
        "<p><b>Add the dock in OBS:</b> <i>Docks → Custom Browser Docks…</i> → "
        "Name: <code>Auto-Broadcast</code>, URL: <code>http://127.0.0.1:8787</code>.</p>"
        "<p>Uses your <b>exact OBS default stream settings</b> — never alters your encoder, "
        "bitrate, resolution, audio, or stream service.</p>"
    )


def script_defaults(settings: Any) -> None:
    if obs is None:
        return
    obs.obs_data_set_default_string(settings, "config_path", str(DEFAULT_CONFIG_PATH))
    obs.obs_data_set_default_bool(settings, "auto_on_manual_start", True)
    obs.obs_data_set_default_bool(settings, "enable_multistream", False)
    obs.obs_data_set_default_string(settings, "topic_override", "")


def script_properties() -> Any:
    if obs is None:
        return None
    props = obs.obs_properties_create()
    obs.obs_properties_add_button(props, "btn_open_dock", "Open Chat Dock URL (http://127.0.0.1:8787)", _on_open_dock_clicked)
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
        "Optional: enable multistream.targets fan-out (off = OBS default only)",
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
    _dock_server.config_path = Path(_settings_state["config_path"])


def script_load(settings: Any) -> None:
    if obs is None:
        return
    script_update(settings)
    obs.obs_frontend_add_event_callback(_on_frontend_event)
    obs.timer_add(_main_thread_tick, 250)
    _start_dock_server_from_cfg()
    _queue_log("Loaded successfully.")


def script_unload() -> None:
    if obs is None:
        return
    _multistream.stop_secondary_outputs(obs)
    _dock_server.stop()
    obs.timer_remove(_main_thread_tick)
    obs.obs_frontend_remove_event_callback(_on_frontend_event)
