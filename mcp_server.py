"""Standard MCP (Model Context Protocol) stdio server for OBS Auto-Broadcast.

Connect this server to ANY MCP-compatible AI:
  - Antigravity (~/.gemini/config/mcp_config.json or `agy mcp add`)
  - Claude Desktop (claude_desktop_config.json)
  - Cursor / VS Code / Windsurf

Usage:
  python mcp_server.py
  python mcp_server.py --config C:\\path\\to\\config.json

Note: stdio MCP MUST never write logs to stdout (only JSON-RPC frames go to
stdout; diagnostics go to stderr).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.mcp_protocol import MCPHandler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OBS Auto-Broadcast MCP stdio server")
    parser.add_argument("--config", help="Optional path to config.json")
    args = parser.parse_args(argv)

    # Ensure UTF-8 framing on Windows consoles
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    handler = MCPHandler(config_path=args.config, allow_dock_proxy=True)
    print("obs-auto-broadcast MCP stdio server started", file=sys.stderr, flush=True)

    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            message = json.loads(raw)
        except json.JSONDecodeError as exc:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        if isinstance(message, list):
            responses = [r for m in message if (r := handler.handle_message(m)) is not None]
            if responses:
                sys.stdout.write(json.dumps(responses, ensure_ascii=False) + "\n")
                sys.stdout.flush()
        elif isinstance(message, dict):
            response = handler.handle_message(message)
            if response is not None:
                sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
                sys.stdout.flush()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
