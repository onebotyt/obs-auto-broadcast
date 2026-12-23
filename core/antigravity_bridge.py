"""Bridge to invoke the local Antigravity CLI (`agy`) with a linked project.

Links a single Antigravity project folder (storing `.agents/rules/stream-context.md`
inside it) so Antigravity always remembers your stream style, game focus, tone,
and language when you chat from the OBS Dock.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from core.config import PROJECT_ROOT
from core.metadata_gen import generate_fallback_metadata, render_styled_thumbnail

STREAM_RULE_RELPATH = Path(".agents") / "rules" / "stream-context.md"


def write_project_stream_rule(project_path: str | Path, project_name: str, stream_memory: str) -> Path:
    """Persist an always_on Antigravity rule inside the linked project folder."""
    root = Path(project_path).expanduser().resolve()
    rule_path = root / STREAM_RULE_RELPATH
    rule_path.parent.mkdir(parents=True, exist_ok=True)
    content = (
        "---\n"
        "trigger: always_on\n"
        "---\n\n"
        f"# Stream Profile: {project_name or root.name}\n\n"
        "Use this channel context whenever creating livestream titles, descriptions, tags, "
        "categories, and thumbnails:\n\n"
        f"{stream_memory.strip() or 'General gaming & live entertainment stream.'}\n\n"
        "## Output Expectations\n"
        "- Titles must be punchy, high-CTR, and under 90 characters.\n"
        "- Descriptions should be 2–4 engaging sentences with a CTA and 3–5 hashtags.\n"
        "- Tags must be 5–8 short alphanumeric tags (no spaces, no `#`).\n"
        "- Thumbnails must be bold, readable 16:9 (`1280x720`) images under 2 MB.\n"
    )
    rule_path.write_text(content, encoding="utf-8")
    return rule_path


def detect_agy_command(configured: str | None = None) -> str | None:
    """Locate the Antigravity CLI executable (`agy`) on Windows/macOS/Linux."""
    candidates = [configured] if configured else []
    candidates.extend(["agy", "agy.exe", "agy.cmd"])
    for cand in candidates:
        if not cand:
            continue
        found = shutil.which(cand)
        if found:
            return found
        path = Path(cand).expanduser()
        if path.exists():
            return str(path)
    return None


def _extract_json_block(text: str) -> dict[str, Any] | None:
    """Parse JSON response from plain text or fenced markdown."""
    raw = (text or "").strip()
    if not raw:
        return None
    # Direct parse
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    # Fenced ```json ... ```
    match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, flags=re.DOTALL | re.IGNORECASE)
    if match:
        try:
            parsed = json.loads(match.group(1))
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    # Outermost {...}
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(raw[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return None


def _wants_immediate_go_live(message: str) -> bool:
    """Heuristic check if user explicitly asked to start/go live right now."""
    lower = message.lower()
    triggers = ("go live", "start stream", "start streaming", "start live", "launch stream")
    return any(t in lower for t in triggers)


def ask_antigravity_for_stream(
    cfg: dict[str, Any],
    user_message: str,
    scene_name: str = "Main",
    screenshot_path: str | Path | None = None,
) -> dict[str, Any]:
    """Send a chat request to Antigravity CLI using the linked project context.

    Returns a dict with:
      - reply: friendly chat message
      - engine: "antigravity" | "gemini_fallback" | "template_fallback"
      - conversation_id: optional resumed/new AGY conversation ID
      - draft: { title, description, category, tags, thumbnail_path }
      - should_go_live: bool
      - warnings: list[str]
    """
    ag_cfg = cfg.get("antigravity", {})
    defaults = cfg.get("defaults", {})
    warnings: list[str] = []

    project_name = str(ag_cfg.get("project_name") or "").strip()
    project_path_str = str(ag_cfg.get("project_path") or "").strip()
    stream_memory = str(ag_cfg.get("stream_memory") or "").strip()
    continue_conv = bool(ag_cfg.get("continue_conversation", True))
    last_conv_id = str(ag_cfg.get("last_conversation_id") or "").strip()
    timeout_sec = int(ag_cfg.get("timeout_seconds", 120))

    thumb_dir = Path(defaults.get("thumbnail_dir", "output/thumbnails"))
    if not thumb_dir.is_absolute():
        thumb_dir = PROJECT_ROOT / thumb_dir
    thumb_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    suggested_thumb = thumb_dir / f"thumb_{stamp}.jpg"

    cwd = PROJECT_ROOT
    if project_path_str:
        p = Path(project_path_str).expanduser()
        if p.exists() and p.is_dir():
            cwd = p
        else:
            warnings.append(f"Linked project folder not found: {project_path_str}. Running from plugin folder.")

    agy_bin = detect_agy_command(ag_cfg.get("cli_command"))
    parsed_meta: dict[str, Any] | None = None
    new_conv_id: str | None = last_conv_id or None
    engine = "antigravity"

    if agy_bin:
        prompt = (
            "You are the livestream producer linked to this OBS Auto-Broadcast plugin.\n"
            f"Linked project: {project_name or cwd.name}\n"
            f"Channel/stream memory: {stream_memory or 'Remember this project style.'}\n"
            f"Current OBS scene: {scene_name}\n"
            f"User request from OBS dock chat: {user_message}\n\n"
            f"If you can generate an image, save a 16:9 (1280x720) thumbnail image to: {suggested_thumb}\n"
            "Do NOT modify OBS settings or run start-stream commands yourself; the OBS dock handles publishing.\n"
            "Respond with STRICT JSON only using these keys:\n"
            '- "reply": short friendly reply for the chat window\n'
            '- "title": punchy livestream title (<= 90 chars)\n'
            '- "description": engaging 2-4 sentence description with CTA and 3-5 hashtags\n'
            '- "category": exact game/category name (e.g., "PUBG: BATTLEGROUNDS", "Just Chatting")\n'
            '- "tags": array of 5-8 short alphanumeric tags (no spaces, no #)\n'
            '- "thumbnail_path": path to the generated thumbnail image, or "" if you did not create one\n'
            '- "go_live": boolean (true only if the user clearly asked to start streaming immediately)'
        )
        cmd = [agy_bin, "-p", prompt, "--output-format", "json"]
        if ag_cfg.get("model"):
            cmd.extend(["--model", str(ag_cfg["model"])])
        if continue_conv and last_conv_id:
            cmd.extend(["--resume", last_conv_id])

        try:
            creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            proc = subprocess.run(
                cmd,
                cwd=str(cwd),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
                creationflags=creationflags,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                outer = _extract_json_block(proc.stdout)
                if outer:
                    if isinstance(outer.get("conversation_id"), str):
                        new_conv_id = outer["conversation_id"]
                    if isinstance(outer.get("session_id"), str) and not new_conv_id:
                        new_conv_id = outer["session_id"]
                    # `agy --output-format json` typically wraps the text under `response`
                    inner_text = outer.get("response") or outer.get("result") or outer.get("text")
                    if isinstance(inner_text, str):
                        parsed_meta = _extract_json_block(inner_text) or None
                        if parsed_meta is None:
                            warnings.append("Antigravity replied with plain text; using fallback metadata structure.")
                    elif "title" in outer:
                        parsed_meta = outer
                else:
                    warnings.append("Could not parse JSON from Antigravity CLI output.")
            else:
                err_tail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()[:280]
                warnings.append(f"Antigravity CLI returned an error: {err_tail}")
        except subprocess.TimeoutExpired:
            warnings.append(f"Antigravity CLI timed out after {timeout_sec}s.")
        except Exception as exc:
            warnings.append(f"Failed to run Antigravity CLI: {exc}")
    else:
        warnings.append(
            "Antigravity CLI (`agy`) not found in PATH. Using local fallback generator. "
            "Install/sign in to `agy` or set antigravity.cli_command in config.json."
        )

    if parsed_meta:
        title = str(parsed_meta.get("title") or user_message).strip()
        description = str(parsed_meta.get("description") or "").strip()
        category = str(parsed_meta.get("category") or defaults.get("category") or "Just Chatting").strip()
        raw_tags = parsed_meta.get("tags")
        tags = (
            [str(t).strip() for t in raw_tags if str(t).strip()]
            if isinstance(raw_tags, list)
            else list(defaults.get("tags", ["live", "stream"]))
        )
        reply = str(parsed_meta.get("reply") or f"Ready! Drafted stream metadata for: {title}").strip()
        should_go_live = bool(parsed_meta.get("go_live")) or (
            bool(ag_cfg.get("auto_start_stream", False)) and _wants_immediate_go_live(user_message)
        )
        candidate_thumb = str(parsed_meta.get("thumbnail_path") or "").strip()
        thumb_path: Path | None = None
        if candidate_thumb and Path(candidate_thumb).exists():
            thumb_path = Path(candidate_thumb)
        elif suggested_thumb.exists():
            thumb_path = suggested_thumb
        else:
            thumb_path = render_styled_thumbnail(
                title=title,
                output_path=suggested_thumb,
                category=category,
                background_image=screenshot_path,
            )
    else:
        # Seamless fallback so the dock always stays useful even before `agy` is authenticated
        fb_meta = generate_fallback_metadata(
            cfg=cfg,
            scene_name=scene_name,
            topic=user_message,
            screenshot_path=screenshot_path,
        )
        title = fb_meta["title"]
        description = fb_meta["description"]
        category = fb_meta["category"]
        tags = fb_meta["tags"]
        thumb_path = Path(fb_meta["thumbnail_path"])
        engine = (
            "gemini_fallback"
            if (cfg.get("manual_stream_fallback", {}).get("use_gemini") and cfg.get("ai", {}).get("gemini_api_key"))
            else "template_fallback"
        )
        reply = (
            f"Drafted a stream using {engine.replace('_', ' ')}! "
            "Review the title, description & thumbnail below, then click Go Live."
        )
        should_go_live = bool(ag_cfg.get("auto_start_stream", False)) and _wants_immediate_go_live(user_message)

    return {
        "reply": reply,
        "engine": engine,
        "conversation_id": new_conv_id,
        "should_go_live": should_go_live,
        "warnings": warnings,
        "draft": {
            "title": title,
            "description": description,
            "category": category,
            "tags": tags,
            "thumbnail_path": str(thumb_path) if thumb_path else None,
        },
    }
