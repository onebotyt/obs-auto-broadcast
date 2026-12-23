"""Shared Model Context Protocol (MCP) JSON-RPC 2.0 handler.

Zero extra SDK dependencies — works cleanly across Python 3.11+ on Windows,
macOS, and Linux, and supports both handshake-based MCP clients (2024-11-05,
2025-03-26, 2025-11-25) and stateless tool calls (2026-07-28).

Used by both:
  - `mcp_server.py` (standard stdio transport for Antigravity, Claude Desktop, Cursor, VS Code)
  - `core/dock_server.py` (`POST /mcp` Streamable HTTP endpoint inside OBS)
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from core.antigravity_bridge import write_project_stream_rule
from core.config import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_STATE_DIR,
    PROJECT_ROOT,
    load_broadcast_state,
    load_config,
    load_stream_history,
    record_stream_history,
    save_broadcast_state,
    save_json_atomic,
)
from core.metadata_gen import render_styled_thumbnail
from core.obs_control import get_stream_status, start_stream, stop_stream
from core.orchestrator import create_and_update_broadcasts, get_enabled_platforms

SERVER_INFO = {
    "name": "obs-auto-broadcast",
    "version": "2.1.0",
}

MCP_INSTRUCTIONS = (
    "This MCP server is for the user's live streams in OBS Studio (always using the user's "
    "exact OBS default stream settings — never alter encoder, bitrate, resolution, audio, or service). "
    "When setting up or starting a stream: "
    "1) First call `get_stream_project_context` to check saved channel memory and recent streams. "
    "2) If no project or stream memory exists yet, create or link a dedicated stream project folder "
    "and call `set_stream_project_context` to save the user's stream memory (games, language, tone, "
    "title style, description format, tags) so next time the user starts a stream from the OBS dock "
    "chat window they don't have to say much. "
    "3) Rely on what the user tells you in chat for the stream topic (no screenshots needed). "
    "4) Generate a catchy title, description, tags, category, and 16:9 thumbnail (use `render_thumbnail` "
    "if you don't have an image generation tool), then call `stage_stream` or `go_live`."
)

SUPPORTED_PROTOCOL_VERSIONS = (
    "2026-07-28",
    "2025-11-25",
    "2025-03-26",
    "2024-11-05",
)

DOCK_CHAT_PATH = DEFAULT_STATE_DIR / "dock_chat.json"


def _persist_section(config_path: Path, section: str, updates: dict[str, Any]) -> None:
    existing: dict[str, Any] = {}
    if config_path.exists():
        try:
            existing = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing = {}
    existing.setdefault(section, {}).update(updates)
    save_json_atomic(config_path, existing)


def _sync_draft_to_dock_file(draft: dict[str, Any], message: str | None = None) -> None:
    """Keep dock UI draft synced even when invoked via stdio MCP."""
    data: dict[str, Any] = {"messages": [], "draft": None, "last_result": None}
    if DOCK_CHAT_PATH.exists():
        try:
            data = json.loads(DOCK_CHAT_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    data["draft"] = draft
    if message:
        msgs = list(data.get("messages", []))
        msgs.append({"role": "assistant", "text": message, "ts": datetime.now().timestamp()})
        data["messages"] = msgs[-40:]
    save_json_atomic(DOCK_CHAT_PATH, data)


def _try_dock_http(cfg: dict[str, Any], endpoint: str, method: str = "GET", body: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Proxy to running OBS Dock Server on localhost so actions hit OBS directly."""
    dock_cfg = cfg.get("dock", {})
    if not dock_cfg.get("enabled", True):
        return None
    host = str(dock_cfg.get("host", "127.0.0.1"))
    port = int(dock_cfg.get("port", 8787))
    url = f"http://{host}:{port}{endpoint}"
    raw = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if raw is not None else {}
    req = urllib.request.Request(url, data=raw, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None


def get_tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "get_stream_status",
            "description": (
                "Get current OBS live status, enabled streaming platforms "
                "(YouTube, Twitch, Kick), linked project info, and active/staged broadcast."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "get_stream_project_context",
            "description": (
                "Read the user's linked stream project profile, saved stream memory "
                "(channel style, game focus, tone, language, rules), and recent stream history "
                "so future streams need very little input from the user."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "set_stream_project_context",
            "description": (
                "Create or link a project folder where stream memory is saved so the AI always "
                "remembers what kind of stream the user does (games, language, tone, title style, "
                "description, tags). Creates the folder if it doesn't exist yet and writes "
                ".agents/rules/stream-context.md inside it."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_name": {"type": "string", "description": "Short channel/project name."},
                    "project_path": {
                        "type": "string",
                        "description": "Absolute path to stream memory project folder (created automatically if missing).",
                    },
                    "stream_memory": {
                        "type": "string",
                        "description": "Persistent memory: what kind of streams this channel does (games, language, tone, style).",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "render_thumbnail",
            "description": (
                "Render a bold 1280x720 JPEG livestream thumbnail (under 2 MB for YouTube) "
                "with LIVE badge, optional category pill, wrapped title text, and optional "
                "background image path (such as generated artwork)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Headline text to render on the thumbnail."},
                    "category": {"type": "string", "description": "Optional game/category badge text."},
                    "background_image": {"type": "string", "description": "Optional path to a background image."},
                    "output_path": {"type": "string", "description": "Optional output JPEG path."},
                },
                "required": ["title"],
                "additionalProperties": False,
            },
        },
        {
            "name": "stage_stream",
            "description": (
                "Save a stream draft (title, description, category, tags, thumbnail_path) "
                "into the OBS dock WITHOUT going live yet. The user can review it or click "
                "Start Streaming in OBS later to publish automatically."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Stream title (<= 100 chars recommended)."},
                    "description": {"type": "string", "description": "Stream description (used by YouTube)."},
                    "category": {"type": "string", "description": "Exact game/category name (Twitch, Kick)."},
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "5-8 short alphanumeric tags (no spaces, no #).",
                    },
                    "thumbnail_path": {"type": "string", "description": "Optional 16:9 thumbnail image path."},
                },
                "required": ["title"],
                "additionalProperties": False,
            },
        },
        {
            "name": "go_live",
            "description": (
                "Create/update broadcasts on all enabled platforms (YouTube new broadcast + "
                "thumbnail, Twitch title/category/tags, Kick title/category/tags) and start "
                "streaming in OBS using the user's EXACT DEFAULT OBS settings (never alters "
                "encoder, bitrate, resolution, audio, or stream service). Pass dry_run=true "
                "to preview safely."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Stream title (<= 100 chars for YouTube)."},
                    "description": {"type": "string", "description": "Stream description (used by YouTube)."},
                    "category": {"type": "string", "description": "Game/category name (e.g., PUBG: BATTLEGROUNDS)."},
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "5-8 short alphanumeric tags (no spaces, no #).",
                    },
                    "thumbnail_path": {"type": "string", "description": "Optional path to 16:9 thumbnail (<= 2 MB)."},
                    "dry_run": {
                        "type": "boolean",
                        "description": "If true, simulate without calling platform APIs or starting OBS.",
                    },
                },
                "required": ["title"],
                "additionalProperties": False,
            },
        },
        {
            "name": "stop_stream",
            "description": "Stop the currently active OBS livestream cleanly.",
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    ]


def get_resource_definitions() -> list[dict[str, Any]]:
    return [
        {
            "uri": "obs://stream/context",
            "name": "Stream Project Context",
            "description": "Linked project memory, stream style, recent streams, and enabled platforms.",
            "mimeType": "application/json",
        },
        {
            "uri": "obs://stream/status",
            "name": "OBS Stream Status",
            "description": "Current OBS live status and latest broadcast state.",
            "mimeType": "application/json",
        },
    ]


def get_prompt_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "setup_stream_memory",
            "description": (
                "Create or link a project where your stream memory is saved so future "
                "streams from the OBS dock chat window need very little input."
            ),
            "arguments": [
                {
                    "name": "stream_style",
                    "description": "Short summary of your channel/games/language (e.g., PUBG PC squads, Hindi+English).",
                    "required": False,
                }
            ],
        },
        {
            "name": "create_stream",
            "description": (
                "Generate a fresh stream title, description, tags, category, and 16:9 "
                "thumbnail using the saved project memory, then stage or go live."
            ),
            "arguments": [
                {
                    "name": "topic",
                    "description": "What you are streaming (e.g., PUBG PC ranked squads).",
                    "required": False,
                },
                {
                    "name": "go_live_now",
                    "description": "Set to 'true' to start OBS immediately, or 'false' to stage first.",
                    "required": False,
                },
            ],
        },
    ]


class MCPHandler:
    """Executes MCP JSON-RPC 2.0 requests against local OBS Auto-Broadcast state."""

    def __init__(
        self,
        config_path: str | Path | None = None,
        allow_dock_proxy: bool = True,
        status_fn: Callable[[], dict[str, Any]] | None = None,
        stage_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        go_live_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        stop_fn: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.config_path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
        self._allow_dock_proxy = allow_dock_proxy
        self._status_fn = status_fn
        self._stage_fn = stage_fn
        self._go_live_fn = go_live_fn
        self._stop_fn = stop_fn

    def _cfg(self) -> dict[str, Any]:
        return load_config(self.config_path)

    def _tool_get_stream_status(self) -> dict[str, Any]:
        if self._status_fn is not None:
            return self._status_fn()
        cfg = self._cfg()
        if self._allow_dock_proxy:
            dock_state = _try_dock_http(cfg, "/api/state", method="GET")
            if dock_state is not None:
                return {
                    "dock_connected": True,
                    "obs": dock_state.get("obs"),
                    "platforms": dock_state.get("platforms"),
                    "project": dock_state.get("project"),
                    "draft": dock_state.get("draft"),
                    "active_broadcast": load_broadcast_state(),
                }
        out: dict[str, Any] = {
            "dock_connected": False,
            "platforms": get_enabled_platforms(cfg),
            "active_broadcast": load_broadcast_state(),
        }
        try:
            out["obs"] = get_stream_status(cfg.get("obs_websocket", {}))
        except Exception as exc:
            out["obs_error"] = str(exc)
        return out

    def _tool_get_project_context(self) -> dict[str, Any]:
        cfg = self._cfg()
        ag = cfg.get("antigravity", {})
        proj_path = str(ag.get("project_path") or "").strip()
        rule_text = ""
        if proj_path:
            rule_file = Path(proj_path).expanduser() / ".agents" / "rules" / "stream-context.md"
            if rule_file.exists():
                try:
                    rule_text = rule_file.read_text(encoding="utf-8")
                except OSError:
                    rule_text = ""
        return {
            "project_name": ag.get("project_name", ""),
            "project_path": proj_path,
            "stream_memory": ag.get("stream_memory", ""),
            "has_memory": bool(str(ag.get("stream_memory") or "").strip()),
            "default_category": cfg.get("defaults", {}).get("category", "Just Chatting"),
            "default_tags": cfg.get("defaults", {}).get("tags", []),
            "enabled_platforms": get_enabled_platforms(cfg),
            "recent_streams": load_stream_history(limit=10),
            "rule_markdown": rule_text,
            "obs_settings_note": "Always uses user's exact OBS default stream settings.",
            "next_step_hint": (
                "Ask the user briefly about their stream style and call `set_stream_project_context` "
                "to create/link a project memory folder."
                if not str(ag.get("stream_memory") or "").strip()
                else "Use the saved stream_memory and recent_streams so the user doesn't have to repeat details."
            ),
        }

    def _tool_set_project_context(self, args: dict[str, Any]) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        for key in ("project_name", "project_path", "stream_memory"):
            if key in args and args[key] is not None:
                updates[key] = str(args[key]).strip()

        # Default to a dedicated stream_project folder inside the plugin dir if user didn't supply one
        if not updates.get("project_path"):
            existing_path = str(self._cfg().get("antigravity", {}).get("project_path") or "").strip()
            updates["project_path"] = existing_path or str((PROJECT_ROOT / "stream_project").resolve())

        target_dir = Path(updates["project_path"]).expanduser()
        target_dir.mkdir(parents=True, exist_ok=True)
        updates["project_path"] = str(target_dir.resolve())

        _persist_section(self.config_path, "antigravity", updates)
        cfg = self._cfg()
        ag = cfg.get("antigravity", {})
        rule_path = str(
            write_project_stream_rule(
                target_dir,
                str(ag.get("project_name") or target_dir.name),
                str(ag.get("stream_memory") or ""),
            )
        )
        return {
            "ok": True,
            "project": {
                "project_name": ag.get("project_name", ""),
                "project_path": ag.get("project_path", ""),
                "stream_memory": ag.get("stream_memory", ""),
            },
            "rule_path": rule_path,
        }

    def _tool_render_thumbnail(self, args: dict[str, Any]) -> dict[str, Any]:
        cfg = self._cfg()
        title = str(args.get("title") or "").strip()
        if not title:
            raise ValueError("title is required")
        thumb_dir = Path(cfg.get("defaults", {}).get("thumbnail_dir", "output/thumbnails"))
        if not thumb_dir.is_absolute():
            thumb_dir = PROJECT_ROOT / thumb_dir
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = Path(args["output_path"]) if args.get("output_path") else (thumb_dir / f"thumb_{stamp}.jpg")
        rendered = render_styled_thumbnail(
            title=title,
            output_path=out_path,
            category=args.get("category"),
            background_image=args.get("background_image"),
        )
        return {"ok": True, "thumbnail_path": str(rendered), "size_bytes": rendered.stat().st_size}

    def _tool_stage_stream(self, args: dict[str, Any]) -> dict[str, Any]:
        draft = {
            "title": str(args.get("title") or "").strip(),
            "description": str(args.get("description") or "").strip(),
            "category": str(args.get("category") or "").strip(),
            "tags": args.get("tags") or [],
            "thumbnail_path": str(args.get("thumbnail_path") or "").strip() or None,
        }
        if not draft["title"]:
            raise ValueError("title is required")

        if self._stage_fn is not None:
            return self._stage_fn(draft)

        cfg = self._cfg()
        if self._allow_dock_proxy:
            dock_res = _try_dock_http(cfg, "/api/stage", method="POST", body={"draft": draft})
            if dock_res is not None:
                return dock_res

        payload = {
            "source": "staged",
            "created_at": datetime.now().timestamp(),
            "consumed": False,
            **draft,
            "ok": True,
        }
        save_broadcast_state(payload)
        record_stream_history(
            title=draft["title"],
            category=draft["category"],
            tags=draft["tags"],
            description=draft["description"],
        )
        _sync_draft_to_dock_file(draft, f"MCP staged stream: '{draft['title']}'")
        return payload

    def _tool_go_live(self, args: dict[str, Any]) -> dict[str, Any]:
        title = str(args.get("title") or "").strip()
        if not title:
            raise ValueError("title is required")
        dry_run = bool(args.get("dry_run", False))
        draft = {
            "title": title,
            "description": str(args.get("description") or "").strip(),
            "category": str(args.get("category") or "").strip() or None,
            "tags": args.get("tags"),
            "thumbnail_path": str(args.get("thumbnail_path") or "").strip() or None,
        }

        cfg = self._cfg()
        if not dry_run:
            if self._go_live_fn is not None:
                return self._go_live_fn(draft)
            if self._allow_dock_proxy:
                dock_res = _try_dock_http(cfg, "/api/go-live", method="POST", body={"draft": draft})
                if dock_res is not None:
                    return dock_res

        result = create_and_update_broadcasts(
            cfg=cfg,
            title=draft["title"],
            description=draft["description"],
            thumbnail_path=draft["thumbnail_path"],
            category=draft["category"],
            tags=draft["tags"],
            source="mcp",
            dry_run=dry_run,
        )
        if not dry_run:
            record_stream_history(
                title=draft["title"],
                category=draft["category"] or cfg.get("defaults", {}).get("category", ""),
                tags=draft["tags"] or [],
                description=draft["description"],
            )
            _sync_draft_to_dock_file(
                {
                    "title": draft["title"],
                    "description": draft["description"],
                    "category": draft["category"] or cfg.get("defaults", {}).get("category", ""),
                    "tags": draft["tags"] or [],
                    "thumbnail_path": draft["thumbnail_path"],
                },
                f"MCP going live with '{draft['title']}' (OBS default settings)",
            )
            try:
                result["obs"] = start_stream(cfg.get("obs_websocket", {}))
            except Exception as exc:
                result["obs"] = {"started": False, "error": str(exc)}
                result["errors"]["obs"] = str(exc)
        return result

    def _tool_stop_stream(self) -> dict[str, Any]:
        if self._stop_fn is not None:
            return self._stop_fn()
        cfg = self._cfg()
        if self._allow_dock_proxy:
            dock_res = _try_dock_http(cfg, "/api/stop", method="POST", body={})
            if dock_res is not None:
                return dock_res
        return {"ok": True, "obs": stop_stream(cfg.get("obs_websocket", {}))}

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = arguments or {}
        if name == "get_stream_status":
            return self._tool_get_stream_status()
        if name == "get_stream_project_context":
            return self._tool_get_project_context()
        if name == "set_stream_project_context":
            return self._tool_set_project_context(args)
        if name == "render_thumbnail":
            return self._tool_render_thumbnail(args)
        if name == "stage_stream":
            return self._tool_stage_stream(args)
        if name == "go_live":
            return self._tool_go_live(args)
        if name == "stop_stream":
            return self._tool_stop_stream()
        raise KeyError(f"Unknown tool: {name}")

    def read_resource(self, uri: str) -> dict[str, Any]:
        if uri == "obs://stream/context":
            payload = self._tool_get_project_context()
        elif uri == "obs://stream/status":
            payload = self._tool_get_stream_status()
        else:
            raise KeyError(f"Unknown resource: {uri}")
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(payload, indent=2, ensure_ascii=False),
                }
            ]
        }

    def get_prompt(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = arguments or {}
        if name == "setup_stream_memory":
            style = str(args.get("stream_style") or "").strip()
            text = (
                "This MCP server (`obs-auto-broadcast`) is for my live streams in OBS Studio.\n"
                "1. Call `get_stream_project_context`.\n"
                f"2. Create/link a stream memory project folder and call `set_stream_project_context` "
                f"saving my stream memory{' (' + style + ')' if style else ''}.\n"
                "3. Keep it concise so next time I start a stream from the OBS dock chat window I don't have to say much."
            )
            return {
                "description": "Create/link a stream memory project.",
                "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
            }
        if name == "create_stream":
            topic = str(args.get("topic") or "today's stream").strip()
            go_live_now = str(args.get("go_live_now") or "false").lower() in ("true", "1", "yes")
            action = "call go_live" if go_live_now else "call stage_stream so the user can review first"
            text = (
                f"Create a livestream for: {topic}.\n"
                "1. First call `get_stream_project_context` so you match the channel's saved memory and recent streams.\n"
                "2. Generate a punchy title (<= 90 chars), engaging description (2-4 sentences + 3-5 hashtags), "
                "exact game/category, and 5-8 short alphanumeric tags.\n"
                "3. Generate a 16:9 thumbnail image (or call `render_thumbnail`).\n"
                f"4. Finally, {action}. Always keep OBS's exact default stream settings."
            )
            return {
                "description": "Create and stage/start a stream matching your saved project memory.",
                "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
            }
        raise KeyError(f"Unknown prompt: {name}")

    def handle_message(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 request or notification; returns None for notifications."""
        msg_id = message.get("id")
        method = message.get("method", "")
        params = message.get("params") or {}

        if "id" not in message:
            return None

        try:
            if method == "initialize":
                req_ver = str(params.get("protocolVersion") or "")
                chosen = req_ver if req_ver in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[1]
                result: dict[str, Any] = {
                    "protocolVersion": chosen,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "prompts": {"listChanged": False},
                    },
                    "serverInfo": SERVER_INFO,
                    "instructions": MCP_INSTRUCTIONS,
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": get_tool_definitions()}
            elif method == "tools/call":
                tool_name = str(params.get("name") or "")
                tool_args = params.get("arguments") or {}
                tool_output = self.call_tool(tool_name, tool_args)
                result = {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(tool_output, indent=2, ensure_ascii=False),
                        }
                    ],
                    "isError": False,
                }
            elif method == "resources/list":
                result = {"resources": get_resource_definitions()}
            elif method == "resources/read":
                result = self.read_resource(str(params.get("uri") or ""))
            elif method == "prompts/list":
                result = {"prompts": get_prompt_definitions()}
            elif method == "prompts/get":
                result = self.get_prompt(str(params.get("name") or ""), params.get("arguments") or {})
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            return {"jsonrpc": "2.0", "id": msg_id, "result": result}
        except KeyError as exc:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": str(exc)},
            }
        except Exception as exc:
            if method == "tools/call":
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": f"Error: {exc}"}],
                        "isError": True,
                    },
                }
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32603, "message": str(exc)},
            }
