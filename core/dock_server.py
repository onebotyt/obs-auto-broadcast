"""Local HTTP server backing the OBS Studio Custom Browser Dock UI.

Runs strictly on 127.0.0.1 (default port 8787) inside a daemon thread started
automatically by `obs_auto_broadcast.py` (or standalone via `python -m core.dock_server`).

Starts/stops OBS using OBS's exact DEFAULT stream settings without modifying
encoder, bitrate, resolution, audio, or stream service configuration.
"""

from __future__ import annotations

import json
import mimetypes
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from core.antigravity_bridge import (
    ask_antigravity_for_stream,
    detect_agy_command,
    write_project_stream_rule,
)
from core.config import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_STATE_DIR,
    PROJECT_ROOT,
    load_config,
    record_stream_history,
    save_broadcast_state,
    save_json_atomic,
)
from core.mcp_protocol import MCPHandler
from core.obs_control import get_stream_status, start_stream, stop_stream
from core.orchestrator import create_and_update_broadcasts, get_enabled_platforms

DOCK_HTML_PATH = PROJECT_ROOT / "dock_ui" / "index.html"
CHAT_STATE_PATH = DEFAULT_STATE_DIR / "dock_chat.json"


class DockStateStore:
    """Thread-safe persistent chat history, active draft, and busy status."""

    def __init__(self, state_path: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._path = state_path or CHAT_STATE_PATH
        self.busy = False
        self.busy_status = ""
        self.messages: list[dict[str, Any]] = []
        self.draft: dict[str, Any] | None = None
        self.last_result: dict[str, Any] | None = None
        self.last_error: str | None = None
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            self.messages = list(data.get("messages", []))[-40:]
            self.draft = data.get("draft")
            self.last_result = data.get("last_result")
        except (OSError, json.JSONDecodeError):
            pass

    def _save_locked(self) -> None:
        save_json_atomic(
            self._path,
            {
                "messages": self.messages[-40:],
                "draft": self.draft,
                "last_result": self.last_result,
            },
        )

    def add_message(self, role: str, text: str, meta: dict[str, Any] | None = None) -> None:
        with self._lock:
            msg: dict[str, Any] = {
                "role": role,
                "text": text,
                "ts": time.time(),
            }
            if meta:
                msg["meta"] = meta
            self.messages.append(msg)
            self._save_locked()

    def set_draft(self, draft: dict[str, Any] | None) -> None:
        with self._lock:
            self.draft = draft
            self._save_locked()

    def set_last_result(self, result: dict[str, Any] | None) -> None:
        with self._lock:
            self.last_result = result
            self._save_locked()

    def set_busy(self, busy: bool, status: str = "") -> None:
        with self._lock:
            self.busy = busy
            self.busy_status = status

    def set_error(self, err: str | None) -> None:
        with self._lock:
            self.last_error = err

    def clear_chat(self) -> None:
        with self._lock:
            self.messages = []
            self.draft = None
            self.last_result = None
            self.last_error = None
            self._save_locked()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "busy": self.busy,
                "busy_status": self.busy_status,
                "messages": list(self.messages),
                "draft": dict(self.draft) if self.draft else None,
                "last_result": self.last_result,
                "last_error": self.last_error,
            }


def _persist_config_section(config_path: Path, section: str, updates: dict[str, Any]) -> None:
    """Update only a specific section inside config.json without wiping other fields."""
    existing: dict[str, Any] = {}
    if config_path.exists():
        try:
            existing = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing = {}
    existing.setdefault(section, {}).update(updates)
    save_json_atomic(config_path, existing)


class DockServer:
    """Manages the localhost HTTP server for the OBS Custom Browser Dock."""

    def __init__(
        self,
        config_path: str | Path | None = None,
        get_scene_fn: Callable[[], str] | None = None,
        start_obs_fn: Callable[[], None] | None = None,
        stop_obs_fn: Callable[[], None] | None = None,
        is_streaming_fn: Callable[[], bool] | None = None,
        log_fn: Callable[[str, bool], None] | None = None,
    ) -> None:
        self.config_path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
        self._get_scene_fn = get_scene_fn
        self._start_obs_fn = start_obs_fn
        self._stop_obs_fn = stop_obs_fn
        self._is_streaming_fn = is_streaming_fn
        self._log = log_fn or (lambda msg, err=False: None)
        self.store = DockStateStore()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.url: str = "http://127.0.0.1:8787"

    def _get_mcp_handler(self) -> MCPHandler:
        def status_fn() -> dict[str, Any]:
            cfg = load_config(self.config_path)
            streaming, scene = self._obs_streaming_and_scene(cfg)
            snap = self.store.snapshot()
            return {
                "dock_connected": True,
                "obs": {"streaming": streaming, "scene": scene},
                "platforms": get_enabled_platforms(cfg),
                "project": cfg.get("antigravity", {}),
                "draft": snap.get("draft"),
                "last_result": snap.get("last_result"),
            }

        def stage_fn(draft: dict[str, Any]) -> dict[str, Any]:
            cfg = load_config(self.config_path)
            return self._publish_draft(cfg, draft, go_live=False)

        def go_live_fn(draft: dict[str, Any]) -> dict[str, Any]:
            cfg = load_config(self.config_path)
            return self._publish_draft(cfg, draft, go_live=True)

        def stop_fn() -> dict[str, Any]:
            cfg = load_config(self.config_path)
            res = self._trigger_stop_obs(cfg)
            self.store.add_message("assistant", "Stopped OBS stream via MCP.")
            return {"ok": True, "obs": res}

        return MCPHandler(
            config_path=self.config_path,
            allow_dock_proxy=False,
            status_fn=status_fn,
            stage_fn=stage_fn,
            go_live_fn=go_live_fn,
            stop_fn=stop_fn,
        )

    def _obs_streaming_and_scene(self, cfg: dict[str, Any]) -> tuple[bool, str]:
        if self._is_streaming_fn and self._get_scene_fn:
            try:
                return bool(self._is_streaming_fn()), str(self._get_scene_fn() or "Main")
            except Exception:
                pass
        try:
            status = get_stream_status(cfg.get("obs_websocket", {}))
            return bool(status.get("streaming")), str(status.get("current_scene") or "Main")
        except Exception:
            return False, "Main"

    def _trigger_start_obs(self, cfg: dict[str, Any]) -> dict[str, Any]:
        """Start OBS streaming using OBS's exact default settings."""
        if self._start_obs_fn is not None:
            self._start_obs_fn()
            return {"started": True, "via": "obs_frontend_default"}
        return start_stream(cfg.get("obs_websocket", {}))

    def _trigger_stop_obs(self, cfg: dict[str, Any]) -> dict[str, Any]:
        if self._stop_obs_fn is not None:
            self._stop_obs_fn()
            return {"stopped": True, "via": "obs_frontend_default"}
        return stop_stream(cfg.get("obs_websocket", {}))

    def _publish_draft(self, cfg: dict[str, Any], draft: dict[str, Any], go_live: bool) -> dict[str, Any]:
        title = str(draft.get("title") or "").strip()
        if not title:
            return {"ok": False, "error": "Title is required before going live."}

        description = str(draft.get("description") or "").strip()
        category = str(draft.get("category") or cfg.get("defaults", {}).get("category", "Just Chatting")).strip()
        raw_tags = draft.get("tags")
        if isinstance(raw_tags, str):
            tags = [t.strip() for t in raw_tags.split(",") if t.strip()]
        elif isinstance(raw_tags, list):
            tags = [str(t).strip() for t in raw_tags if str(t).strip()]
        else:
            tags = list(cfg.get("defaults", {}).get("tags", []))
        thumbnail_path = draft.get("thumbnail_path") or None

        self.store.set_draft(
            {
                "title": title,
                "description": description,
                "category": category,
                "tags": tags,
                "thumbnail_path": thumbnail_path,
            }
        )

        if not go_live:
            payload = {
                "source": "staged",
                "created_at": time.time(),
                "consumed": False,
                "title": title,
                "description": description,
                "category": category,
                "tags": tags,
                "thumbnail_path": thumbnail_path,
                "ok": True,
            }
            save_broadcast_state(payload)
            self.store.set_last_result({"mode": "staged", **payload})
            self.store.add_message("assistant", f"Staged '{title}' — click Start Streaming in OBS whenever ready.")
            return payload

        result = create_and_update_broadcasts(
            cfg=cfg,
            title=title,
            description=description,
            thumbnail_path=thumbnail_path,
            category=category,
            tags=tags,
            source="antigravity",
            dry_run=False,
        )

        obs_info: dict[str, Any]
        try:
            obs_info = self._trigger_start_obs(cfg)
            result["obs"] = obs_info
            # Treat OBS stream start separately so user sees clearly even if no API keys are configured yet
            if not result["platforms"] and obs_info.get("started"):
                result["note"] = "Started OBS with your default settings (no platform APIs enabled yet)."
        except Exception as exc:
            result["obs"] = {"started": False, "error": str(exc)}
            result["errors"]["obs"] = str(exc)

        self.store.set_last_result({"mode": "live", **result})
        record_stream_history(title=title, category=category, tags=tags, description=description)
        links = [
            f"{p.upper()}: {info.get('url', '')}"
            for p, info in result.get("platforms", {}).items()
            if info.get("ok")
        ]
        summary_msg = f"Going live with '{title}' using your OBS default settings!"
        if links:
            summary_msg += "\n" + "\n".join(links)
        if result.get("errors"):
            summary_msg += "\nWarnings: " + "; ".join(f"{k}: {v}" for k, v in result["errors"].items())
        self.store.add_message("assistant", summary_msg)
        return result

    def _run_chat_job(self, user_message: str) -> None:
        self.store.set_busy(True, "Calling Antigravity...")
        self.store.set_error(None)
        try:
            cfg = load_config(self.config_path)
            _, scene_name = self._obs_streaming_and_scene(cfg)

            res = ask_antigravity_for_stream(
                cfg=cfg,
                user_message=user_message,
                scene_name=scene_name,
            )

            if res.get("conversation_id"):
                _persist_config_section(
                    self.config_path,
                    "antigravity",
                    {"last_conversation_id": res["conversation_id"]},
                )

            self.store.set_draft(res["draft"])
            note_meta = {"engine": res["engine"], "warnings": res["warnings"]}
            self.store.add_message("assistant", res["reply"], meta=note_meta)

            if res.get("should_go_live"):
                self.store.set_busy(True, "Creating broadcast & starting OBS...")
                self._publish_draft(cfg, res["draft"], go_live=True)
        except Exception as exc:
            self.store.set_error(str(exc))
            self.store.add_message("assistant", f"Error: {exc}")
            self._log(f"Dock chat error: {exc}", True)
        finally:
            self.store.set_busy(False, "")

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        dock = self

        class Handler(BaseHTTPRequestHandler):
            def _send_json(self, code: int, data: dict[str, Any]) -> None:
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length <= 0:
                    return {}
                raw = self.rfile.read(length)
                return json.loads(raw.decode("utf-8"))

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path

                if path in ("/", "/index.html"):
                    if not DOCK_HTML_PATH.exists():
                        self.send_response(404)
                        self.end_headers()
                        return
                    body = DOCK_HTML_PATH.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if path == "/api/state":
                    cfg = load_config(dock.config_path)
                    streaming, scene = dock._obs_streaming_and_scene(cfg)
                    ag = cfg.get("antigravity", {})
                    snap = dock.store.snapshot()
                    snap["obs"] = {"streaming": streaming, "scene": scene}
                    snap["platforms"] = get_enabled_platforms(cfg)
                    snap["dock_url"] = dock.url
                    snap["agy_found"] = bool(detect_agy_command(ag.get("cli_command")))
                    snap["project"] = {
                        "project_name": ag.get("project_name", ""),
                        "project_path": ag.get("project_path", ""),
                        "stream_memory": ag.get("stream_memory", ""),
                        "auto_start_stream": bool(ag.get("auto_start_stream", False)),
                        "continue_conversation": bool(ag.get("continue_conversation", True)),
                        "cli_command": ag.get("cli_command", ""),
                        "model": ag.get("model", ""),
                        "last_conversation_id": ag.get("last_conversation_id", ""),
                    }
                    mcp_script = str((PROJECT_ROOT / "mcp_server.py").resolve())
                    python_exe = sys.executable
                    mcp_json = json.dumps(
                        {
                            "mcpServers": {
                                "obs-auto-broadcast": {
                                    "command": python_exe,
                                    "args": [mcp_script],
                                }
                            }
                        },
                        indent=2,
                    )
                    agy_add_cmd = f'agy mcp add obs-auto-broadcast "{python_exe}" "{mcp_script}"'
                    ai_setup_prompt = (
                        "This MCP server (obs-auto-broadcast) is for my live streams in OBS Studio. "
                        "First call get_stream_project_context. Then create or link a project where you "
                        "save my stream memory (games, language, tone, title style, description, tags) "
                        "using set_stream_project_context so next time I start a stream from the OBS dock "
                        "chat window I don't have to say much. Always keep my exact OBS default stream settings."
                    )
                    snap["mcp_connection"] = {
                        "http_url": f"{dock.url}/mcp",
                        "stdio_script": mcp_script,
                        "mcp_json": mcp_json,
                        "agy_add_cmd": agy_add_cmd,
                        "ai_setup_prompt": ai_setup_prompt,
                    }
                    self._send_json(200, snap)
                    return

                if path == "/api/thumbnail":
                    snap = dock.store.snapshot()
                    draft = snap.get("draft") or {}
                    thumb = draft.get("thumbnail_path")
                    if not thumb or not Path(thumb).exists():
                        self.send_response(404)
                        self.end_headers()
                        return
                    tpath = Path(thumb)
                    data = tpath.read_bytes()
                    mime = mimetypes.guess_type(str(tpath))[0] or "image/jpeg"
                    self.send_response(200)
                    self.send_header("Content-Type", mime)
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return

                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path

                try:
                    body = self._read_json()
                except Exception:
                    self._send_json(400, {"ok": False, "error": "Invalid JSON body."})
                    return

                if path == "/mcp":
                    handler = dock._get_mcp_handler()
                    if isinstance(body, list):
                        responses = [r for m in body if (r := handler.handle_message(m)) is not None]
                        if not responses:
                            self.send_response(202)
                            self.end_headers()
                            return
                        raw = json.dumps(responses, ensure_ascii=False).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                        return
                    resp = handler.handle_message(body)
                    if resp is None:
                        self.send_response(202)
                        self.end_headers()
                        return
                    self._send_json(200, resp)
                    return

                if path == "/api/chat":
                    msg = str(body.get("message") or "").strip()
                    if not msg:
                        self._send_json(400, {"ok": False, "error": "Message cannot be empty."})
                        return
                    if dock.store.busy:
                        self._send_json(409, {"ok": False, "error": "Still working on the previous request..."})
                        return
                    dock.store.add_message("user", msg)
                    worker = threading.Thread(target=dock._run_chat_job, args=(msg,), daemon=True)
                    worker.start()
                    self._send_json(202, {"ok": True, "queued": True})
                    return

                if path == "/api/go-live":
                    cfg = load_config(dock.config_path)
                    draft = body.get("draft") or dock.store.snapshot().get("draft") or {}
                    res = dock._publish_draft(cfg, draft, go_live=True)
                    self._send_json(200, res)
                    return

                if path == "/api/stage":
                    cfg = load_config(dock.config_path)
                    draft = body.get("draft") or dock.store.snapshot().get("draft") or {}
                    res = dock._publish_draft(cfg, draft, go_live=False)
                    self._send_json(200, res)
                    return

                if path == "/api/stop":
                    cfg = load_config(dock.config_path)
                    try:
                        res = dock._trigger_stop_obs(cfg)
                        dock.store.add_message("assistant", "Stopped OBS stream.")
                        self._send_json(200, {"ok": True, "obs": res})
                    except Exception as exc:
                        self._send_json(500, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/project":
                    updates = {
                        "project_name": str(body.get("project_name") or "").strip(),
                        "project_path": str(body.get("project_path") or "").strip(),
                        "stream_memory": str(body.get("stream_memory") or "").strip(),
                        "auto_start_stream": bool(body.get("auto_start_stream", False)),
                        "continue_conversation": bool(body.get("continue_conversation", True)),
                        "cli_command": str(body.get("cli_command") or "").strip(),
                        "model": str(body.get("model") or "").strip(),
                    }
                    if not updates["project_path"]:
                        updates["project_path"] = str((PROJECT_ROOT / "stream_project").resolve())
                    p = Path(updates["project_path"]).expanduser()
                    p.mkdir(parents=True, exist_ok=True)
                    updates["project_path"] = str(p.resolve())
                    _persist_config_section(dock.config_path, "antigravity", updates)
                    rule_path = str(
                        write_project_stream_rule(
                            p, updates["project_name"] or p.name, updates["stream_memory"]
                        )
                    )
                    self._send_json(200, {"ok": True, "rule_path": rule_path, "project_path": updates["project_path"]})
                    return

                if path == "/api/clear-chat":
                    dock.store.clear_chat()
                    _persist_config_section(dock.config_path, "antigravity", {"last_conversation_id": ""})
                    self._send_json(200, {"ok": True})
                    return

                self._send_json(404, {"ok": False, "error": "Not found"})

        return Handler

    def start(self, host: str = "127.0.0.1", port: int = 8787) -> str:
        """Start the local HTTP server in a background daemon thread."""
        if self._server is not None:
            return self.url
        self.url = f"http://{host}:{port}"
        self._server = ThreadingHTTPServer((host, port), self._make_handler())
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self._log(f"Dock server running at {self.url}", False)
        return self.url

    def stop(self) -> None:
        """Stop the HTTP server cleanly."""
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
            self._thread = None


def main() -> int:
    """Allow running the dock server standalone for preview/debugging."""
    cfg = load_config()
    dock_cfg = cfg.get("dock", {})
    host = str(dock_cfg.get("host", "127.0.0.1"))
    port = int(dock_cfg.get("port", 8787))
    server = DockServer(log_fn=lambda msg, err=False: print(msg))
    url = server.start(host=host, port=port)
    print(f"OBS Auto-Broadcast Dock ready -> {url}")
    print("Press Ctrl+C to stop.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        server.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
